"""Profiles, customer-owned purchase history, detailed receipts and permissioned interaction records."""

from typing import Annotated, Literal
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from infrastructure import audit, database
from services.logistics import FIELDS, event
from services.mail import tracking_url

Channel = Literal["email", "telefono", "whatsapp", "tienda", "web"]


class DeliveryUpdate(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )
    direccion: str | None = Field(None, max_length=400)
    colonia: str | None = Field(None, max_length=150)
    cp: str | None = Field(None, pattern=r"^([0-9]{5})?$")
    ciudad: str | None = Field(None, max_length=120)
    estado: str | None = Field(None, max_length=80)
    referencias: str | None = Field(None, max_length=300)
    recibe: str | None = Field(None, max_length=100)
    telefono: str | None = Field(None, pattern=r"^(\+?[0-9 ()-]{7,25})?$")
    latitud: float | None = Field(None, ge=-90, le=90)
    longitud: float | None = Field(None, ge=-180, le=180)

    @field_validator(
        "direccion", "colonia", "ciudad", "estado", "referencias", "recibe", "telefono"
    )
    @classmethod
    def clean(cls, value: str | None) -> str | None:
        if value is not None and value == "":
            return None
        if value and any(not c.isprintable() for c in value):
            raise ValueError("El campo contiene caracteres de control.")
        return value

    @field_validator("cp")
    @classmethod
    def clean_cp(cls, value: str | None) -> str | None:
        return None if value == "" else value

    @field_validator("telefono")
    @classmethod
    def phone(cls, value: str | None) -> str | None:
        if value and not 7 <= sum(ch.isdigit() for ch in value) <= 15:
            raise ValueError("Revisa el número de teléfono.")
        return value

    @model_validator(mode="after")
    def coordinates(self):
        if ("latitud" in self.model_fields_set) != (
            "longitud" in self.model_fields_set
        ) or (self.latitud is None) != (self.longitud is None):
            raise ValueError("Proporciona o elimina ambas coordenadas.")
        return self


class Interaction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canal: Channel
    tipo: Literal["consulta", "seguimiento", "soporte", "contacto"]


def save_profile(app: FastAPI, customer_id: int, body) -> None:
    with database(app) as (_, cur):
        cur.execute(
            "SELECT * FROM clientes WHERE id=%s AND activo FOR UPDATE", (customer_id,)
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(401, "Inicia sesión de nuevo.")
        binding = f"clientes:{customer_id}"
        shipping = app.state.vault.open(binding, row["entrega_segura"])
        changed = []
        for key in FIELDS:
            if key in body.model_fields_set and shipping.get(key) != getattr(body, key):
                val = getattr(body, key)
                if val is None:
                    shipping.pop(key, None)
                else:
                    shipping[key] = val
                changed.append(key)
        envelope = (
            app.state.vault.seal(binding, shipping)
            if changed
            else row["entrega_segura"]
        )
        contact = (
            body.preferencia_contacto
            if "preferencia_contacto" in body.model_fields_set
            else row["preferencia_contacto"]
        )
        channel = body.canal_preferido or row["canal_preferido"]
        cur.execute(
            """UPDATE clientes SET nombre=%s,preferencia_contacto=%s,canal_preferido=%s,
                       entrega_segura=%s WHERE id=%s""",
            (body.nombre, contact, channel, envelope, customer_id),
        )
        actor = f"cliente:{customer_id}"
        if changed:
            event(cur, customer_id, None, "entrega.modificada", actor, campos=changed)
        audit(cur, "account.profile", str(customer_id), actor)
        event(cur, customer_id, None, "perfil.actualizado", actor)


def purchase_page(app, cid: int, page: int) -> dict:
    with database(app) as (_, cur):
        cur.execute(
            """SELECT id,producto_id,producto_nombre AS producto,monto_centavos,
                      costo_envio_centavos,estado,pago_id,pago_verificado,
                      paqueteria,guia_rastreo,notas_envio,
                      creado_en,actualizado_en,entrega_segura
               FROM ordenes
               WHERE cliente_id=%s ORDER BY id DESC LIMIT 21 OFFSET %s""",
            (cid, (page - 1) * 20),
        )
        rows = cur.fetchall()
        page_rows = rows[:20]
        order_ids = [r["id"] for r in page_rows]
        items_by_order: dict[int, list[dict]] = {}
        if order_ids:
            cur.execute(
                """SELECT orden_id,producto_id,producto_nombre,cantidad,precio_unitario_centavos
                   FROM orden_items WHERE orden_id = ANY(%s) ORDER BY id""",
                (order_ids,),
            )
            for item in cur.fetchall():
                oid = item.pop("orden_id")
                items_by_order.setdefault(oid, []).append(item)

    result = []
    for row in page_rows:
        data = app.state.vault.open(f"ordenes:{row['id']}", row.pop("entrega_segura"))
        line_items = items_by_order.get(row["id"]) or [
            {
                "producto_id": row["producto_id"],
                "producto_nombre": row["producto"] or "Producto histórico",
                "cantidad": 1,
                "precio_unitario_centavos": max(
                    0, int(row["monto_centavos"]) - int(row.get("costo_envio_centavos") or 0)
                )
                or int(row["monto_centavos"]),
            }
        ]
        result.append(
            {
                **row,
                "entrega": data,
                "items": line_items,
                "rastreo_url": tracking_url(row.get("paqueteria", ""), row.get("guia_rastreo", "")),
            }
        )
    return {"items": result, "page": page, "siguiente": len(rows) > 20}


def attach_crm(app, customer, require_admin, require_write):
    @app.get("/api/clientes/ordenes")
    def my_orders(
        user: Annotated[dict, Depends(customer)], page: int = Query(1, ge=1, le=100000)
    ):
        return purchase_page(app, user["id"], page)

    @app.get("/api/clientes/ordenes/{orden_id}/ticket")
    def order_ticket(orden_id: int, user: Annotated[dict, Depends(customer)]):
        with database(app) as (_, cur):
            cur.execute(
                """SELECT id,producto_id,producto_nombre AS producto,monto_centavos,
                          costo_envio_centavos,estado,pago_id,pago_verificado,
                          paqueteria,guia_rastreo,notas_envio,
                          creado_en,actualizado_en,entrega_segura
                   FROM ordenes WHERE id=%s AND cliente_id=%s""",
                (orden_id, user["id"]),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Pedido no encontrado.")
            cur.execute(
                """SELECT producto_id,producto_nombre,cantidad,precio_unitario_centavos
                   FROM orden_items WHERE orden_id=%s ORDER BY id""",
                (orden_id,),
            )
            line_items = cur.fetchall()
        delivery = app.state.vault.open(f"ordenes:{row['id']}", row.pop("entrega_segura"))
        shipping_cents = int(row.get("costo_envio_centavos") or 0)
        total_cents = int(row["monto_centavos"])
        subtotal_cents = max(0, total_cents - shipping_cents)
        if not line_items:
            line_items = [
                {
                    "producto_id": row["producto_id"],
                    "producto_nombre": row["producto"] or "Producto histórico",
                    "cantidad": 1,
                    "precio_unitario_centavos": subtotal_cents or total_cents,
                }
            ]
        return {
            **row,
            "cliente": {"nombre": user["nombre"], "email": user["email"]},
            "entrega": delivery,
            "items": line_items,
            "subtotal_centavos": subtotal_cents,
            "costo_envio_centavos": shipping_cents,
            "total_centavos": total_cents,
            "rastreo_url": tracking_url(row.get("paqueteria", ""), row.get("guia_rastreo", "")),
        }

    @app.get("/api/admin/clientes/{cid}/historial")
    def history(
        cid: int,
        admin: Annotated[dict, Depends(require_admin)],
        page: int = Query(1, ge=1, le=100000),
    ):
        with database(app) as (_, cur):
            cur.execute("SELECT id FROM clientes WHERE id=%s", (cid,))
            if not cur.fetchone():
                raise HTTPException(404, "Cliente no encontrado.")
            cur.execute(
                """SELECT id,orden_id,tipo,canal,actor,detalle,fecha FROM cliente_eventos
                           WHERE cliente_id=%s ORDER BY id DESC LIMIT 21 OFFSET %s""",
                (cid, (page - 1) * 20),
            )
            events = cur.fetchall()
        return {
            "compras": purchase_page(app, cid, page),
            "eventos": events[:20],
            "mas_eventos": len(events) > 20,
        }

    @app.post("/api/admin/clientes/{cid}/interacciones", status_code=201)
    def interaction(
        cid: int, body: Interaction, admin: Annotated[dict, Depends(require_write)]
    ):
        with database(app) as (_, cur):
            cur.execute("SELECT id FROM clientes WHERE id=%s FOR KEY SHARE", (cid,))
            if not cur.fetchone():
                raise HTTPException(404, "Cliente no encontrado.")
            event(cur, cid, None, body.tipo, app.state.username, body.canal)
        return {"ok": True}
