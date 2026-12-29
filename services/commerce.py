"""Checkout, multi-item cart, stock reconciliation, tracking emails and audited order fulfilment."""

from typing import Annotated, Literal
from uuid import UUID
import hmac
import logging
from datetime import datetime, timezone
from decimal import Decimal
from fastapi import (
    BackgroundTasks,
    Depends,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from accounts import current, customer as require_customer, throttle, write as write_customer
from infrastructure import PUBLISHED, database
from services import mail
from services.crm import DeliveryUpdate
from services.inventory import adjust_stock
from services.logistics import event
from services.payments import verify_signature, matches


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class OrderState(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    estado: Literal[
        "pendiente", "pagada", "en_preparacion", "enviada", "entregada", "cancelada"
    ]
    paqueteria: str | None = Field(default=None, max_length=80)
    guia_rastreo: str | None = Field(default=None, max_length=120)
    notas_envio: str | None = Field(default=None, max_length=300)


class CartAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    producto_id: int = Field(ge=1)
    cantidad: int = Field(default=1, ge=1, le=99)


class CartQty(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cantidad: int = Field(ge=0, le=99)


def _shipping_for(app, subtotal_cents: int) -> int:
    if subtotal_cents <= 0:
        return 0
    cost = int(getattr(app.state.settings, "shipping_cost_cents", 0) or 0)
    threshold = int(getattr(app.state.settings, "free_shipping_cents", 200000) or 0)
    if cost <= 0:
        return 0
    if threshold > 0 and subtotal_cents >= threshold:
        return 0
    return cost


def read_cart(app, customer_id: int) -> dict:
    with database(app) as (_, cur):
        cur.execute(
            """SELECT c.producto_id, c.cantidad, m.nombre, m.precio_centavos,
                      m.imagen_url, m.stock, m.sku, m.lote,
                      COALESCE((m.extra_json::jsonb->>'published')::boolean, true) AS published,
                      COALESCE(m.extra_json::jsonb->>'availability', 'available') AS availability
               FROM carrito_items c
               JOIN mezcales m ON m.id = c.producto_id
               WHERE c.cliente_id = %s
               ORDER BY c.actualizado_en DESC, c.producto_id ASC""",
            (customer_id,),
        )
        rows = cur.fetchall()

    items = []
    subtotal = 0
    total_bottles = 0
    for r in rows:
        stock = int(r["stock"])
        disponible = bool(r["published"]) and r["availability"] == "available" and stock > 0
        qty = min(int(r["cantidad"]), stock) if disponible else 0
        line_cents = qty * int(r["precio_centavos"])
        if disponible and qty > 0:
            subtotal += line_cents
            total_bottles += qty
        items.append(
            {
                "producto_id": r["producto_id"],
                "nombre": r["nombre"],
                "precio_centavos": int(r["precio_centavos"]),
                "imagen_url": r["imagen_url"],
                "cantidad": int(r["cantidad"]),
                "cantidad_valida": qty,
                "stock": stock,
                "sku": r["sku"],
                "lote": r["lote"],
                "disponible": disponible,
                "subtotal_centavos": line_cents,
            }
        )

    shipping = _shipping_for(app, subtotal)
    return {
        "items": items,
        "subtotal_centavos": subtotal,
        "envio_centavos": shipping,
        "total_centavos": subtotal + shipping,
        "envio_gratis_desde_centavos": int(
            getattr(app.state.settings, "free_shipping_cents", 200000) or 0
        ),
        "total_botellas": total_bottles,
    }


def reserve(app, user: dict, product_id: int, key: UUID) -> dict:
    with database(app) as (_, cur):
        cur.execute(
            """SELECT c.entrega_segura FROM clientes c JOIN customer_sessions s ON s.cliente_id=c.id
                       WHERE c.id=%s AND s.token_hash=%s AND c.activo AND s.expires>extract(epoch FROM now())
                       FOR SHARE OF c,s""",
            (user["id"], user["token_hash"]),
        )
        active = cur.fetchone()
        if not active:
            raise HTTPException(401, "La sesión ya no está activa.")
        shipping = app.state.vault.open(
            f"clientes:{user['id']}", active["entrega_segura"]
        )
        if not all(shipping.get(k) for k in ("direccion", "ciudad", "cp")):
            raise HTTPException(400, "Completa tu dirección de envío antes de comprar.")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(key),))
        cur.execute("SELECT * FROM ordenes WHERE checkout_key=%s FOR UPDATE", (key,))
        order = cur.fetchone()
        if order:
            if order["cliente_id"] != user["id"] or order["producto_id"] != product_id:
                raise HTTPException(409, "La referencia pertenece a otra compra.")
            if order["estado"] != "pendiente" or order["pago_verificado"]:
                raise HTTPException(409, "Esta compra ya se procesó. Revisa tu cuenta.")
            if order["checkout_url"]:
                return order
            if (
                order["intento_en"]
                and (datetime.now(timezone.utc) - order["intento_en"]).total_seconds()
                < 30
            ):
                raise HTTPException(
                    409, "Se está preparando este pago. Reintenta en unos segundos."
                )
        else:
            cur.execute(
                "SELECT id,nombre,precio_centavos,stock FROM mezcales WHERE id=%s AND "
                + PUBLISHED
                + " AND COALESCE(extra_json::jsonb->>'availability','available')='available' FOR SHARE",
                (product_id,),
            )
            item = cur.fetchone()
            if not item:
                raise HTTPException(404, "Producto no disponible.")
            if int(item["stock"]) <= 0:
                raise HTTPException(409, "Esta expresión está agotada actualmente.")
            cur.execute(
                """INSERT INTO ordenes(producto_id,producto_nombre,monto_centavos,costo_envio_centavos,cliente_id,creado_en,checkout_key)
                           VALUES(%s,%s,%s,0,%s,%s,%s) RETURNING *""",
                (
                    item["id"],
                    item["nombre"],
                    item["precio_centavos"],
                    user["id"],
                    stamp(),
                    key,
                ),
            )
            order = cur.fetchone()
            cur.execute(
                """INSERT INTO orden_items(orden_id,producto_id,producto_nombre,cantidad,precio_unitario_centavos)
                   VALUES(%s,%s,%s,1,%s)""",
                (order["id"], item["id"], item["nombre"], item["precio_centavos"]),
            )
            delivery = {k: v for k, v in shipping.items() if v is not None}
            envelope = app.state.vault.seal(f"ordenes:{order['id']}", delivery)
            cur.execute(
                "UPDATE ordenes SET entrega_segura=%s WHERE id=%s",
                (envelope, order["id"]),
            )
            event(cur, user["id"], order["id"], "orden.creada", f"cliente:{user['id']}")
        cur.execute("UPDATE ordenes SET intento_en=now() WHERE id=%s", (order["id"],))
        return order


def reserve_cart(app, user: dict, key: UUID) -> tuple[dict, list[dict]]:
    with database(app) as (_, cur):
        cur.execute(
            """SELECT c.entrega_segura FROM clientes c JOIN customer_sessions s ON s.cliente_id=c.id
               WHERE c.id=%s AND s.token_hash=%s AND c.activo AND s.expires>extract(epoch FROM now())
               FOR SHARE OF c,s""",
            (user["id"], user["token_hash"]),
        )
        active = cur.fetchone()
        if not active:
            raise HTTPException(401, "La sesión ya no está activa.")
        shipping = app.state.vault.open(
            f"clientes:{user['id']}", active["entrega_segura"]
        )
        if not all(shipping.get(k) for k in ("direccion", "ciudad", "cp")):
            raise HTTPException(400, "Completa tu dirección de envío antes de comprar.")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(key),))
        cur.execute("SELECT * FROM ordenes WHERE checkout_key=%s FOR UPDATE", (key,))
        order = cur.fetchone()
        if order:
            if order["cliente_id"] != user["id"]:
                raise HTTPException(409, "La referencia pertenece a otra compra.")
            if order["estado"] != "pendiente" or order["pago_verificado"]:
                raise HTTPException(409, "Esta compra ya se procesó. Revisa tu cuenta.")
            cur.execute(
                "SELECT producto_id,producto_nombre,cantidad,precio_unitario_centavos FROM orden_items WHERE orden_id=%s ORDER BY id",
                (order["id"],),
            )
            items = cur.fetchall()
            if order["checkout_url"]:
                return order, items
            if (
                order["intento_en"]
                and (datetime.now(timezone.utc) - order["intento_en"]).total_seconds()
                < 30
            ):
                raise HTTPException(
                    409, "Se está preparando este pago. Reintenta en unos segundos."
                )
        else:
            cur.execute(
                """SELECT c.producto_id, c.cantidad, m.nombre, m.precio_centavos, m.stock
                   FROM carrito_items c
                   JOIN mezcales m ON m.id = c.producto_id
                   WHERE c.cliente_id = %s AND """
                + PUBLISHED.replace("extra_json", "m.extra_json")
                + """ AND COALESCE(m.extra_json::jsonb->>'availability','available')='available'
                   ORDER BY c.producto_id ASC FOR SHARE OF m""",
                (user["id"],),
            )
            rows = cur.fetchall()
            if not rows:
                raise HTTPException(400, "Tu carrito está vacío o contiene productos no disponibles.")
            for r in rows:
                if int(r["stock"]) < int(r["cantidad"]):
                    raise HTTPException(
                        409,
                        f"Stock insuficiente para {r['nombre']} (disponibles: {r['stock']}). Ajusta tu carrito.",
                    )
            subtotal = sum(int(r["precio_centavos"]) * int(r["cantidad"]) for r in rows)
            shipping_cents = _shipping_for(app, subtotal)
            total_cents = subtotal + shipping_cents
            summary = " + ".join(
                f"{r['cantidad']}× {r['nombre']}" if r["cantidad"] > 1 or len(rows) > 1 else r["nombre"]
                for r in rows
            )[:300]
            cur.execute(
                """INSERT INTO ordenes(producto_id,producto_nombre,monto_centavos,costo_envio_centavos,cliente_id,creado_en,checkout_key)
                   VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    rows[0]["producto_id"],
                    summary,
                    total_cents,
                    shipping_cents,
                    user["id"],
                    stamp(),
                    key,
                ),
            )
            order = cur.fetchone()
            items = []
            for r in rows:
                cur.execute(
                    """INSERT INTO orden_items(orden_id,producto_id,producto_nombre,cantidad,precio_unitario_centavos)
                       VALUES(%s,%s,%s,%s,%s)""",
                    (
                        order["id"],
                        r["producto_id"],
                        r["nombre"],
                        int(r["cantidad"]),
                        int(r["precio_centavos"]),
                    ),
                )
                items.append(
                    {
                        "producto_id": r["producto_id"],
                        "producto_nombre": r["nombre"],
                        "cantidad": int(r["cantidad"]),
                        "precio_unitario_centavos": int(r["precio_centavos"]),
                    }
                )
            delivery = {k: v for k, v in shipping.items() if v is not None}
            envelope = app.state.vault.seal(f"ordenes:{order['id']}", delivery)
            cur.execute(
                "UPDATE ordenes SET entrega_segura=%s WHERE id=%s",
                (envelope, order["id"]),
            )
            event(cur, user["id"], order["id"], "orden.creada", f"cliente:{user['id']}")
        cur.execute("UPDATE ordenes SET intento_en=now() WHERE id=%s", (order["id"],))
        return order, items


REVERSAL_STATUSES = {"refunded", "charged_back"}
STATE_ORDER = ["pendiente", "pagada", "en_preparacion", "enviada", "entregada"]


def valid_transition(before: str, after: str) -> bool:
    """Solo avanza; cancelar es posible antes de la entrega."""
    if before in {"cancelada", "entregada"}:
        return False
    if after == "cancelada":
        return True
    return STATE_ORDER.index(after) > STATE_ORDER.index(before)


def reverse_payment(app, payment: dict, payment_id: str, external: str, status: str):
    with database(app) as (_, cur):
        cur.execute("SELECT * FROM ordenes WHERE id=%s FOR UPDATE", (int(external),))
        order = cur.fetchone()
        if (
            not order
            or order["pago_id"] != payment_id
            or not order["pago_verificado"]
            or not matches(payment, order, app.state.settings.collector_id, payment_id)
        ):
            return
        after = "cancelada" if order["estado"] in {"pagada", "en_preparacion"} else order["estado"]
        cur.execute(
            "UPDATE ordenes SET estado=%s,pago_verificado=false,actualizado_en=%s WHERE id=%s",
            (after, stamp(), order["id"]),
        )
        if after == "cancelada":
            cur.execute(
                "SELECT producto_id,cantidad FROM orden_items WHERE orden_id=%s AND producto_id IS NOT NULL",
                (order["id"],),
            )
            line_items = cur.fetchall()
            if not line_items and order.get("producto_id"):
                line_items = [{"producto_id": order["producto_id"], "cantidad": 1}]
            for li in line_items:
                adjust_stock(
                    cur,
                    int(li["producto_id"]),
                    delta=int(li["cantidad"]),
                    tipo="devolucion",
                    motivo=f"Reverso de pago orden #{order['id']} ({status})",
                    actor="mercadopago",
                    orden_id=order["id"],
                )
        event(
            cur,
            order["cliente_id"],
            order["id"],
            "pago.revertido",
            "mercadopago",
            "web",
            motivo=status,
            anterior=order["estado"],
            nuevo=after,
        )
    app.state.catalog_cache.clear()
    logging.getLogger("valerion").warning(
        "pago_revertido orden=%s pago=%s estado=%s", external, payment_id, status
    )


def reconcile(app, payment: dict, payment_id: str) -> tuple[int | None, list[dict]]:
    external = str(payment.get("external_reference", ""))
    status = payment.get("status")
    if not external.isascii() or not external.isdecimal() or len(external) > 10:
        return None, []
    if status in REVERSAL_STATUSES:
        reverse_payment(app, payment, payment_id, external, status)
        return None, []
    if status != "approved":
        return None, []
    low_stock_alerts: list[dict] = []
    with database(app) as (_, cur):
        cur.execute("SELECT * FROM ordenes WHERE id=%s FOR UPDATE", (int(external),))
        order = cur.fetchone()
        if not order or not matches(
            payment, order, app.state.settings.collector_id, payment_id
        ):
            logging.getLogger("valerion").warning(
                "pago_sin_conciliar orden=%s pago=%s", external, payment_id
            )
            return None, []
        if order["pago_id"] and order["pago_id"] != payment_id:
            event(
                cur,
                order["cliente_id"],
                order["id"],
                "pago.requiere_revision",
                "mercadopago",
                "web",
                motivo="otro pago aprobado",
            )
            return None, []
        cur.execute(
            "INSERT INTO pago_recibos VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING orden_id",
            (payment_id, order["id"]),
        )
        if not cur.fetchone():
            return None, []
        before = order["estado"]
        after = "pagada" if before == "pendiente" else before
        if before == "cancelada":
            event(
                cur,
                order["cliente_id"],
                order["id"],
                "pago.requiere_revision",
                "mercadopago",
                "web",
                motivo="pago aprobado sobre orden cancelada",
            )
        cur.execute(
            "UPDATE ordenes SET estado=%s,pago_id=%s,pago_verificado=true,actualizado_en=%s WHERE id=%s",
            (after, payment_id, stamp(), order["id"]),
        )
        if before != "cancelada":
            cur.execute(
                "SELECT producto_id,cantidad FROM orden_items WHERE orden_id=%s AND producto_id IS NOT NULL",
                (order["id"],),
            )
            line_items = cur.fetchall()
            if not line_items and order.get("producto_id"):
                line_items = [{"producto_id": order["producto_id"], "cantidad": 1}]
            for li in line_items:
                res = adjust_stock(
                    cur,
                    int(li["producto_id"]),
                    delta=-int(li["cantidad"]),
                    tipo="venta_online",
                    motivo=f"Orden #{order['id']} · Mercado Pago",
                    actor="mercadopago",
                    orden_id=order["id"],
                )
                if res and res["stock"] <= res["stock_minimo"]:
                    low_stock_alerts.append(res)
            if order["cliente_id"]:
                cur.execute(
                    "DELETE FROM carrito_items WHERE cliente_id=%s",
                    (order["cliente_id"],),
                )
        event(
            cur,
            order["cliente_id"],
            order["id"],
            "pago.confirmado",
            "mercadopago",
            anterior=before,
            nuevo=after,
        )
        if order["cliente_id"] and before != "cancelada":
            cur.execute(
                "INSERT INTO correo_pendiente(orden_id) VALUES(%s) ON CONFLICT DO NOTHING",
                (order["id"],),
            )
    app.state.catalog_cache.clear()
    return order["id"], low_stock_alerts


def attach(app, templates, require_admin, require_write, current_session):
    @app.get("/api/clientes/carrito", tags=["Carrito"])
    def get_cart(user: Annotated[dict, Depends(require_customer)]):
        return read_cart(app, user["id"])

    @app.post("/api/clientes/carrito", tags=["Carrito"])
    def add_to_cart(body: CartAdd, user: Annotated[dict, Depends(write_customer)]):
        with database(app) as (_, cur):
            cur.execute(
                "SELECT id,nombre,stock FROM mezcales WHERE id=%s AND "
                + PUBLISHED
                + " AND COALESCE(extra_json::jsonb->>'availability','available')='available'",
                (body.producto_id,),
            )
            prod = cur.fetchone()
            if not prod or int(prod["stock"]) <= 0:
                raise HTTPException(409, "Esta expresión no está disponible o se encuentra agotada.")
            cur.execute(
                "SELECT cantidad FROM carrito_items WHERE cliente_id=%s AND producto_id=%s",
                (user["id"], body.producto_id),
            )
            existing = cur.fetchone()
            target = (int(existing["cantidad"]) if existing else 0) + body.cantidad
            if target > int(prod["stock"]):
                raise HTTPException(
                    409,
                    f"Solo hay {prod['stock']} botellas disponibles de {prod['nombre']}.",
                )
            cur.execute(
                """INSERT INTO carrito_items(cliente_id,producto_id,cantidad,actualizado_en)
                   VALUES(%s,%s,%s,now())
                   ON CONFLICT (cliente_id,producto_id)
                   DO UPDATE SET cantidad=EXCLUDED.cantidad, actualizado_en=now()""",
                (user["id"], body.producto_id, target),
            )
        return read_cart(app, user["id"])

    @app.put("/api/clientes/carrito/{producto_id}", tags=["Carrito"])
    def update_cart_item(
        producto_id: int, body: CartQty, user: Annotated[dict, Depends(write_customer)]
    ):
        with database(app) as (_, cur):
            if body.cantidad == 0:
                cur.execute(
                    "DELETE FROM carrito_items WHERE cliente_id=%s AND producto_id=%s",
                    (user["id"], producto_id),
                )
            else:
                cur.execute(
                    "SELECT id,nombre,stock FROM mezcales WHERE id=%s AND "
                    + PUBLISHED
                    + " AND COALESCE(extra_json::jsonb->>'availability','available')='available'",
                    (producto_id,),
                )
                prod = cur.fetchone()
                if not prod or int(prod["stock"]) < body.cantidad:
                    raise HTTPException(
                        409,
                        f"Stock disponible insuficiente ({prod['stock'] if prod else 0} botellas).",
                    )
                cur.execute(
                    """INSERT INTO carrito_items(cliente_id,producto_id,cantidad,actualizado_en)
                       VALUES(%s,%s,%s,now())
                       ON CONFLICT (cliente_id,producto_id)
                       DO UPDATE SET cantidad=EXCLUDED.cantidad, actualizado_en=now()""",
                    (user["id"], producto_id, body.cantidad),
                )
        return read_cart(app, user["id"])

    @app.delete("/api/clientes/carrito/{producto_id}", tags=["Carrito"])
    def remove_cart_item(
        producto_id: int, user: Annotated[dict, Depends(write_customer)]
    ):
        with database(app) as (_, cur):
            cur.execute(
                "DELETE FROM carrito_items WHERE cliente_id=%s AND producto_id=%s",
                (user["id"], producto_id),
            )
        return read_cart(app, user["id"])

    @app.post("/api/clientes/ordenes/{orden_id}/reordenar", tags=["Carrito"])
    def reorder_items(
        orden_id: int, user: Annotated[dict, Depends(write_customer)]
    ):
        added = 0
        with database(app) as (_, cur):
            cur.execute(
                "SELECT id,producto_id FROM ordenes WHERE id=%s AND cliente_id=%s",
                (orden_id, user["id"]),
            )
            order = cur.fetchone()
            if not order:
                raise HTTPException(404, "Pedido no encontrado.")
            cur.execute(
                "SELECT producto_id,cantidad FROM orden_items WHERE orden_id=%s AND producto_id IS NOT NULL",
                (orden_id,),
            )
            lines = cur.fetchall()
            if not lines and order["producto_id"]:
                lines = [{"producto_id": order["producto_id"], "cantidad": 1}]
            for line in lines:
                cur.execute(
                    "SELECT id,stock FROM mezcales WHERE id=%s AND "
                    + PUBLISHED
                    + " AND COALESCE(extra_json::jsonb->>'availability','available')='available'",
                    (line["producto_id"],),
                )
                prod = cur.fetchone()
                if prod and int(prod["stock"]) > 0:
                    qty = min(int(line["cantidad"]), int(prod["stock"]))
                    cur.execute(
                        """INSERT INTO carrito_items(cliente_id,producto_id,cantidad,actualizado_en)
                           VALUES(%s,%s,%s,now())
                           ON CONFLICT (cliente_id,producto_id)
                           DO UPDATE SET cantidad=LEAST(carrito_items.cantidad + EXCLUDED.cantidad, %s), actualizado_en=now()""",
                        (user["id"], prod["id"], qty, int(prod["stock"])),
                    )
                    added += 1
        if added == 0:
            raise HTTPException(409, "Los productos de este pedido ya no están disponibles.")
        return {"ok": True, "agregados": added, "carrito": read_cart(app, user["id"])}

    @app.post("/comprar-carrito")
    def checkout_cart(
        request: Request,
        csrf: Annotated[str | None, Form(max_length=128)] = None,
        checkout_key: Annotated[UUID | None, Form()] = None,
        acepto_terminos: Annotated[str | None, Form(max_length=8)] = None,
    ):
        user = current(request)
        if not user:
            return RedirectResponse("/cuenta/login", 303)
        if not csrf or not hmac.compare_digest(csrf.encode(), user["csrf"].encode()):
            raise HTTPException(403, "Recarga Mi cuenta para continuar con el pago.")
        if not checkout_key:
            raise HTTPException(422, "Recarga la página para iniciar la compra.")
        if not app.state.gateway:
            raise HTTPException(503, "Mercado Pago no está configurado.")
        if not all(user.get(k) for k in ("direccion", "cp", "ciudad")):
            raise HTTPException(400, "Completa tu dirección de envío antes de comprar.")
        if mail.configured(app) and not user.get("email_verificado"):
            raise HTTPException(
                403,
                "Verifica tu correo antes de comprar. Puedes pedir un nuevo enlace en Mi cuenta.",
            )
        if app.state.settings.consent_required and acepto_terminos not in {"on", "true"}:
            raise HTTPException(
                400,
                "Acepta los Términos y la política de envíos y devoluciones para continuar.",
            )
        throttle(app, f"checkout:{user['id']}", 15)
        order, items = reserve_cart(app, user, checkout_key)
        if order["checkout_url"]:
            return RedirectResponse(order["checkout_url"], 303)
        origin = app.state.settings.origin
        mp_items = [
            {
                "id": str(it["producto_id"] or order["id"]),
                "title": it["producto_nombre"],
                "quantity": int(it["cantidad"]),
                "unit_price": float(Decimal(it["precio_unitario_centavos"]) / 100),
                "currency_id": "MXN",
            }
            for it in items
        ]
        shipping_cents = int(order.get("costo_envio_centavos") or 0)
        if shipping_cents > 0:
            mp_items.append(
                {
                    "id": "envio",
                    "title": "Envío asegurado Valerion",
                    "quantity": 1,
                    "unit_price": float(Decimal(shipping_cents) / 100),
                    "currency_id": "MXN",
                }
            )
        data = {
            "items": mp_items,
            "back_urls": {
                "success": origin + "/cuenta?pago=aprobado",
                "failure": origin + "/cuenta?pago=fallido#carrito",
                "pending": origin + "/cuenta?pago=pendiente",
            },
            "external_reference": str(order["id"]),
            "metadata": {"checkout_key": str(checkout_key)},
            "payer": {"email": user["email"]},
        }
        if origin.startswith("https:"):
            data["notification_url"] = origin + "/api/pagos/webhook?source_news=webhooks"
            data["auto_return"] = "approved"
        try:
            url, preference_id = app.state.gateway.preference(data, str(checkout_key))
        except HTTPException:
            with database(app) as (_, cur):
                cur.execute(
                    "UPDATE ordenes SET intento_en=NULL WHERE id=%s AND checkout_url IS NULL",
                    (order["id"],),
                )
            raise
        with database(app) as (_, cur):
            cur.execute(
                "UPDATE ordenes SET checkout_url=COALESCE(checkout_url,%s),preferencia_id=COALESCE(preferencia_id,%s) WHERE id=%s RETURNING checkout_url",
                (url, preference_id, order["id"]),
            )
            checkout_url = cur.fetchone()["checkout_url"]
        return RedirectResponse(checkout_url, 303)

    @app.post("/comprar/{product_id}")
    def checkout(
        product_id: int,
        request: Request,
        csrf: Annotated[str | None, Form(max_length=128)] = None,
        checkout_key: Annotated[UUID | None, Form()] = None,
        acepto_terminos: Annotated[str | None, Form(max_length=8)] = None,
    ):
        user = current(request)
        if not user:
            return RedirectResponse("/cuenta/login", 303)
        if not csrf or not hmac.compare_digest(csrf.encode(), user["csrf"].encode()):
            raise HTTPException(403, "Recarga la ficha del producto para comprar.")
        if not checkout_key:
            raise HTTPException(422, "Recarga la ficha para iniciar la compra.")
        if not app.state.gateway:
            raise HTTPException(503, "Mercado Pago no está configurado.")
        if not all(user.get(k) for k in ("direccion", "cp", "ciudad")):
            raise HTTPException(400, "Completa tu dirección de envío antes de comprar.")
        if mail.configured(app) and not user.get("email_verificado"):
            raise HTTPException(
                403,
                "Verifica tu correo antes de comprar. Puedes pedir un nuevo enlace en Mi cuenta.",
            )
        if app.state.settings.consent_required and acepto_terminos not in {"on", "true"}:
            raise HTTPException(
                400,
                "Acepta los Términos y la política de envíos y devoluciones para continuar.",
            )
        throttle(app, f"checkout:{user['id']}", 15)
        order = reserve(app, user, product_id, checkout_key)
        if order["checkout_url"]:
            return RedirectResponse(order["checkout_url"], 303)
        origin = app.state.settings.origin
        data = {
            "items": [
                {
                    "id": str(product_id),
                    "title": order["producto_nombre"],
                    "quantity": 1,
                    "unit_price": float(Decimal(order["monto_centavos"]) / 100),
                    "currency_id": "MXN",
                }
            ],
            "back_urls": {
                "success": origin + "/cuenta",
                "failure": f"{origin}/producto/{product_id}?pago=fallido",
                "pending": f"{origin}/producto/{product_id}?pago=pendiente",
            },
            "external_reference": str(order["id"]),
            "metadata": {"checkout_key": str(checkout_key)},
            "payer": {"email": user["email"]},
        }
        if origin.startswith("https:"):
            data["notification_url"] = origin + "/api/pagos/webhook?source_news=webhooks"
            data["auto_return"] = "approved"
        try:
            url, preference_id = app.state.gateway.preference(data, str(checkout_key))
        except HTTPException:
            with database(app) as (_, cur):
                cur.execute(
                    "UPDATE ordenes SET intento_en=NULL WHERE id=%s AND checkout_url IS NULL",
                    (order["id"],),
                )
            raise
        with database(app) as (_, cur):
            cur.execute(
                "UPDATE ordenes SET checkout_url=COALESCE(checkout_url,%s),preferencia_id=COALESCE(preferencia_id,%s) WHERE id=%s RETURNING checkout_url",
                (url, preference_id, order["id"]),
            )
            return RedirectResponse(cur.fetchone()["checkout_url"], 303)

    @app.post("/api/pagos/webhook", include_in_schema=False)
    def webhook(request: Request, background_tasks: BackgroundTasks):
        params = request.query_params
        if not app.state.gateway:
            raise HTTPException(503, "Integración no configurada.")
        payment_id = params.get("data.id", "") or params.get("id", "")
        verify_signature(
            app.state.settings.webhook_secret,
            payment_id,
            request.headers.get("x-request-id", ""),
            request.headers.get("x-signature", ""),
        )
        if (params.get("type") or params.get("topic") or "payment") == "payment":
            order_id, alerts = reconcile(
                app, app.state.gateway.payment(payment_id), payment_id
            )
            if order_id:
                background_tasks.add_task(mail.deliver, app, order_id)
                background_tasks.add_task(mail.notify_owner, app, order_id)
            for alert in alerts:
                background_tasks.add_task(
                    mail.notify_low_stock,
                    app,
                    alert["nombre"],
                    alert["stock"],
                    alert["stock_minimo"],
                )
        return Response(status_code=200)

    @app.put("/api/admin/ordenes/{orden_id}/estado", tags=["Ventas"])
    def update_state(
        orden_id: int,
        body: OrderState,
        background_tasks: BackgroundTasks,
        admin: Annotated[dict, Depends(require_write)],
    ):
        with database(app) as (_, cur):
            cur.execute(
                "SELECT cliente_id,estado,paqueteria,guia_rastreo,notas_envio FROM ordenes WHERE id=%s FOR UPDATE",
                (orden_id,),
            )
            order = cur.fetchone()
            if not order:
                raise HTTPException(404, "Orden no encontrada.")
            paq = order["paqueteria"] if body.paqueteria is None else body.paqueteria
            guia = order["guia_rastreo"] if body.guia_rastreo is None else body.guia_rastreo
            notas = order["notas_envio"] if body.notas_envio is None else body.notas_envio
            tracking_changed = (
                paq != order["paqueteria"]
                or guia != order["guia_rastreo"]
                or notas != order["notas_envio"]
            )
            state_changed = order["estado"] != body.estado
            if state_changed and not valid_transition(order["estado"], body.estado):
                raise HTTPException(
                    409,
                    f"No se puede pasar de {order['estado']} a {body.estado}.",
                )
            if state_changed or tracking_changed:
                cur.execute(
                    """UPDATE ordenes
                       SET estado=%s, paqueteria=%s, guia_rastreo=%s, notas_envio=%s, actualizado_en=%s
                       WHERE id=%s""",
                    (body.estado, paq, guia, notas, stamp(), orden_id),
                )
                if state_changed:
                    event(
                        cur,
                        order["cliente_id"],
                        orden_id,
                        "estado.modificado",
                        app.state.username,
                        "web",
                        anterior=order["estado"],
                        nuevo=body.estado,
                    )
                if tracking_changed:
                    event(
                        cur,
                        order["cliente_id"],
                        orden_id,
                        "envio.guia_actualizada",
                        app.state.username,
                        "web",
                        paqueteria=paq,
                        guia=guia,
                    )
        if body.estado == "enviada" and (state_changed or tracking_changed):
            background_tasks.add_task(mail.notify_shipped, app, orden_id)
        elif state_changed and body.estado in {"en_preparacion", "entregada", "cancelada"}:
            background_tasks.add_task(mail.notify_status_change, app, orden_id, body.estado)
        return {"ok": True, "estado": body.estado, "paqueteria": paq, "guia_rastreo": guia}

    @app.put("/api/admin/ordenes/{orden_id}/entrega", tags=["Ventas"])
    def change_delivery(
        orden_id: int,
        body: DeliveryUpdate,
        admin: Annotated[dict, Depends(require_write)],
    ):
        changes = body.model_dump(exclude_unset=True)
        with database(app) as (_, cur):
            cur.execute(
                "SELECT cliente_id,entrega_segura,estado FROM ordenes WHERE id=%s FOR UPDATE",
                (orden_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Orden no encontrada.")
            if row["estado"] in {"entregada", "cancelada"}:
                raise HTTPException(409, "La orden está cerrada.")
            binding = f"ordenes:{orden_id}"
            data = app.state.vault.open(binding, row["entrega_segura"])
            changed = [k for k, v in changes.items() if data.get(k) != v]
            if changed:
                data.update(changes)
                if not all(data.get(k) for k in ("direccion", "ciudad", "cp")):
                    raise HTTPException(
                        422, "Se requiere la dirección completa para corregir un envío."
                    )
                data.pop("direccion_envio", None)
                cur.execute(
                    "UPDATE ordenes SET entrega_segura=%s,actualizado_en=%s WHERE id=%s",
                    (app.state.vault.seal(binding, data), stamp(), orden_id),
                )
                event(
                    cur,
                    row["cliente_id"],
                    orden_id,
                    "orden.entrega_modificada",
                    app.state.username,
                    campos=changed,
                )
        return {"ok": True}

    @app.get("/api/admin/ventas", tags=["Ventas"])
    def sales(
        admin: Annotated[dict, Depends(require_admin)],
        page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(500, ge=1, le=500),
    ):
        with database(app) as (_, cur):
            cur.execute(
                """SELECT o.id,o.estado,o.monto_centavos,o.costo_envio_centavos,o.pago_id,
                          o.paqueteria,o.guia_rastreo,o.notas_envio,
                          o.creado_en,o.actualizado_en,
                          o.entrega_segura,COALESCE(o.producto_nombre,m.nombre) producto,c.nombre cliente,c.email
                   FROM ordenes o
                   LEFT JOIN mezcales m ON m.id=o.producto_id
                   LEFT JOIN clientes c ON c.id=o.cliente_id
                   ORDER BY o.id DESC LIMIT %s OFFSET %s""",
                (page_size, (page - 1) * page_size),
            )
            orders = cur.fetchall()
            order_ids = [o["id"] for o in orders]
            items_by_order: dict[int, list[dict]] = {}
            if order_ids:
                cur.execute(
                    """SELECT orden_id,producto_nombre,cantidad,precio_unitario_centavos
                       FROM orden_items WHERE orden_id = ANY(%s) ORDER BY id""",
                    (order_ids,),
                )
                for it in cur.fetchall():
                    oid = it.pop("orden_id")
                    items_by_order.setdefault(oid, []).append(it)
            cur.execute("""SELECT count(*) AS orders,coalesce(sum(monto_centavos) FILTER(WHERE estado NOT IN ('cancelada','pendiente')),0) AS amount_centavos,
                        (SELECT count(*) FROM clientes WHERE activo) AS customers FROM ordenes""")
            metrics = cur.fetchone()
        for order in orders:
            data = app.state.vault.open(
                f"ordenes:{order['id']}", order.pop("entrega_segura")
            )
            partes = [
                data.get("direccion"),
                f"Col. {data['colonia']}" if data.get("colonia") else None,
                f"C.P. {data['cp']}" if data.get("cp") else None,
                data.get("ciudad"),
                data.get("estado"),
                f"Tel: {data['telefono']}" if data.get("telefono") else None,
                f"Recibe: {data['recibe']}" if data.get("recibe") else None,
                f"Ref: {data['referencias']}" if data.get("referencias") else None,
            ]
            order["direccion_envio"] = data.get("direccion_envio") or ", ".join(
                str(p) for p in partes if p
            )
            order["items"] = items_by_order.get(order["id"]) or [
                {
                    "producto_nombre": order["producto"] or "Producto histórico",
                    "cantidad": 1,
                    "precio_unitario_centavos": int(order["monto_centavos"]),
                }
            ]
        return {
            "orders": orders,
            "metrics": metrics,
            "page": page,
            "page_size": page_size,
        }

    @app.get("/admin/ventas", include_in_schema=False)
    def sales_page(request: Request):
        if not current_session(request):
            return RedirectResponse("/admin/login", 303)
        return templates.TemplateResponse(
            request=request, name="sales.html", context={"username": app.state.username}
        )
