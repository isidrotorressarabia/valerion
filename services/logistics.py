"""Transactional upgrade for legacy order/profile records, inventory, cart and delivery history."""

from decimal import Decimal
from psycopg import Cursor, sql
from services.privacy import DeliveryVault

FIELDS = (
    "direccion",
    "colonia",
    "cp",
    "ciudad",
    "estado",
    "referencias",
    "recibe",
    "telefono",
    "latitud",
    "longitud",
)


def _import_columns(
    cur: Cursor, vault: DeliveryVault, table: str, fields: tuple[str, ...]
) -> None:
    cur.execute(
        """SELECT column_name FROM information_schema.columns
                   WHERE table_schema=current_schema() AND table_name=%s""",
        (table,),
    )
    legacy = sorted({r["column_name"] for r in cur.fetchall()} & set(fields))
    if not legacy:
        return
    columns = sql.SQL(",").join(map(sql.Identifier, legacy))
    query = sql.SQL("SELECT id, {} FROM {} WHERE id>%s ORDER BY id LIMIT 250").format(
        columns, sql.Identifier(table)
    )
    last_id = -1
    while True:
        cur.execute(query, (last_id,))
        rows = cur.fetchall()
        if not rows:
            break
        for row in rows:
            last_id = row.pop("id")
            values = {
                k: str(v) if isinstance(v, Decimal) else v
                for k, v in row.items()
                if v is not None
            }
            if values:
                cur.execute(
                    sql.SQL("UPDATE {} SET entrega_segura=%s WHERE id=%s").format(
                        sql.Identifier(table)
                    ),
                    (vault.seal(f"{table}:{last_id}", values), last_id),
                )
    for name in legacy:
        cur.execute(
            sql.SQL("ALTER TABLE {} DROP COLUMN {}").format(
                sql.Identifier(table), sql.Identifier(name)
            )
        )


def upgrade(cur: Cursor, vault: DeliveryVault) -> None:
    cur.execute(
        """SELECT 1 FROM information_schema.columns
           WHERE table_schema=current_schema() AND table_name='mezcales' AND column_name='stock'"""
    )
    first_inventory = cur.fetchone() is None

    cur.execute("""ALTER TABLE clientes ADD COLUMN IF NOT EXISTS entrega_segura text;
        ALTER TABLE clientes ADD COLUMN IF NOT EXISTS canal_preferido text NOT NULL DEFAULT 'email';
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS cliente_id integer REFERENCES clientes(id);
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS entrega_segura text;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS actualizado_en text;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS producto_nombre text;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS checkout_key uuid;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS checkout_url text;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS preferencia_id text;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS intento_en timestamptz;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS pago_verificado boolean NOT NULL DEFAULT false;
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS paqueteria text NOT NULL DEFAULT '';
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS guia_rastreo text NOT NULL DEFAULT '';
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS notas_envio text NOT NULL DEFAULT '';
        ALTER TABLE ordenes ADD COLUMN IF NOT EXISTS costo_envio_centavos integer NOT NULL DEFAULT 0;
        ALTER TABLE mezcales ADD COLUMN IF NOT EXISTS stock integer NOT NULL DEFAULT 20 CHECK(stock >= 0);
        ALTER TABLE mezcales ADD COLUMN IF NOT EXISTS stock_minimo integer NOT NULL DEFAULT 5 CHECK(stock_minimo >= 0);
        ALTER TABLE mezcales ADD COLUMN IF NOT EXISTS sku text NOT NULL DEFAULT '';
        ALTER TABLE mezcales ADD COLUMN IF NOT EXISTS lote text NOT NULL DEFAULT '';
        CREATE UNIQUE INDEX IF NOT EXISTS ordenes_checkout_key ON ordenes(checkout_key);
        CREATE INDEX IF NOT EXISTS ordenes_cliente ON ordenes(cliente_id,id DESC);
        CREATE INDEX IF NOT EXISTS ordenes_pago ON ordenes(pago_id) WHERE pago_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS account_limits_expiry ON account_limits(expires);
        CREATE TABLE IF NOT EXISTS cliente_eventos(
           id bigserial PRIMARY KEY, cliente_id integer REFERENCES clientes(id), orden_id integer REFERENCES ordenes(id),
           tipo text NOT NULL, canal text NOT NULL, actor text NOT NULL, detalle jsonb NOT NULL DEFAULT '{}',
           fecha timestamptz NOT NULL DEFAULT now());
        CREATE INDEX IF NOT EXISTS eventos_cliente ON cliente_eventos(cliente_id,id DESC);
        CREATE TABLE IF NOT EXISTS pago_recibos(pago_id text PRIMARY KEY, orden_id integer NOT NULL UNIQUE REFERENCES ordenes(id));
        CREATE TABLE IF NOT EXISTS correo_pendiente(orden_id integer PRIMARY KEY REFERENCES ordenes(id),
           enviado_en timestamptz, intentos integer NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS inventario_movimientos(
           id bigserial PRIMARY KEY,
           producto_id integer NOT NULL REFERENCES mezcales(id) ON DELETE CASCADE,
           tipo text NOT NULL,
           cantidad integer NOT NULL,
           stock_anterior integer NOT NULL,
           stock_nuevo integer NOT NULL,
           motivo text NOT NULL DEFAULT '',
           actor text NOT NULL,
           orden_id integer REFERENCES ordenes(id) ON DELETE SET NULL,
           creado_en timestamptz NOT NULL DEFAULT now());
        CREATE INDEX IF NOT EXISTS inv_mov_prod_idx ON inventario_movimientos(producto_id, id DESC);
        CREATE INDEX IF NOT EXISTS inv_mov_time_idx ON inventario_movimientos(id DESC);
        CREATE TABLE IF NOT EXISTS carrito_items(
           cliente_id integer NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
           producto_id integer NOT NULL REFERENCES mezcales(id) ON DELETE CASCADE,
           cantidad integer NOT NULL CHECK(cantidad > 0 AND cantidad <= 99),
           actualizado_en timestamptz NOT NULL DEFAULT now(),
           PRIMARY KEY (cliente_id, producto_id));
        CREATE TABLE IF NOT EXISTS orden_items(
           id bigserial PRIMARY KEY,
           orden_id integer NOT NULL REFERENCES ordenes(id) ON DELETE CASCADE,
           producto_id integer REFERENCES mezcales(id) ON DELETE SET NULL,
           producto_nombre text NOT NULL,
           cantidad integer NOT NULL CHECK(cantidad > 0),
           precio_unitario_centavos integer NOT NULL CHECK(precio_unitario_centavos > 0));
        CREATE INDEX IF NOT EXISTS orden_items_orden_idx ON orden_items(orden_id);""")

    if first_inventory:
        cur.execute(
            """UPDATE mezcales
               SET stock = CASE WHEN COALESCE(extra_json::jsonb->>'availability','available')='sold_out' THEN 0 ELSE 20 END,
                   sku = CASE WHEN sku='' THEN 'VAL-' || lpad(id::text, 3, '0') ELSE sku END"""
        )

    cur.execute("""INSERT INTO metadata(key,value) VALUES('public_revision','1') ON CONFLICT DO NOTHING;
                   CREATE OR REPLACE FUNCTION bump_public_revision() RETURNS trigger LANGUAGE plpgsql AS $$
                   BEGIN UPDATE metadata SET value=(value::bigint+1)::text WHERE key='public_revision'; RETURN NULL; END $$;
                   CREATE OR REPLACE FUNCTION immutable_crm_event() RETURNS trigger LANGUAGE plpgsql AS $$
                   BEGIN RAISE EXCEPTION 'El historial es de solo inserción'; END $$;
                   CREATE OR REPLACE TRIGGER immutable_events BEFORE UPDATE OR DELETE OR TRUNCATE ON cliente_eventos
                   FOR EACH STATEMENT EXECUTE FUNCTION immutable_crm_event();""")
    for table in ("mezcales", "studio", "site_content"):
        cur.execute(
            sql.SQL("""CREATE OR REPLACE TRIGGER revision_publica AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {}
                               FOR EACH STATEMENT EXECUTE FUNCTION bump_public_revision()""").format(
                sql.Identifier(table)
            )
        )
    cur.execute("SELECT value FROM metadata WHERE key='delivery_key_check'")
    sentinel = cur.fetchone()
    if sentinel:
        vault.open("metadata:delivery_key_check", sentinel["value"])
    else:
        cur.execute(
            "INSERT INTO metadata(key,value) VALUES('delivery_key_check',%s)",
            (vault.seal("metadata:delivery_key_check", {"v": 1}),),
        )
    _import_columns(cur, vault, "clientes", FIELDS)
    _import_columns(
        cur, vault, "ordenes", ("direccion_envio", "telefono", "latitud", "longitud")
    )
    cur.execute("""UPDATE ordenes o SET producto_nombre=m.nombre FROM mezcales m
                   WHERE o.producto_nombre IS NULL AND o.producto_id=m.id""")
    cur.execute("""ALTER TABLE correo_pendiente ADD COLUMN IF NOT EXISTS proximo_intento timestamptz NOT NULL DEFAULT now();
                   ALTER TABLE correo_pendiente ADD COLUMN IF NOT EXISTS reservado_hasta timestamptz""")
    cur.execute("""INSERT INTO metadata(key,value) VALUES('commerce_schema','6')
                   ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value WHERE metadata.value <> EXCLUDED.value""")


def event(
    cur: Cursor,
    customer: int | None,
    order: int | None,
    kind: str,
    actor: str,
    channel: str = "web",
    **detail: str | list[str],
) -> None:
    from psycopg.types.json import Jsonb

    cur.execute(
        """INSERT INTO cliente_eventos(cliente_id,orden_id,tipo,canal,actor,detalle)
                   VALUES(%s,%s,%s,%s,%s,%s)""",
        (customer, order, kind, channel, actor, Jsonb(detail)),
    )
