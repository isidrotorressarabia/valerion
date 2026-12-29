"""Gestión de inventario, Kardex auditable y exportación CSV."""

import csv
import io
import json
from typing import Annotated, Literal
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from psycopg import Cursor
from pydantic import BaseModel, ConfigDict, Field
from infrastructure import audit, database


class StockMovementInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    tipo: Literal["entrada", "venta", "merma", "ajuste"]
    cantidad: int = Field(ge=0, le=999999)
    motivo: str = Field(default="", max_length=250)
    sku: str | None = Field(default=None, max_length=60)
    lote: str | None = Field(default=None, max_length=60)
    stock_minimo: int | None = Field(default=None, ge=0, le=999999)


class PublishToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    published: bool


def adjust_stock(
    cur: Cursor,
    product_id: int,
    delta: int,
    tipo: str,
    motivo: str,
    actor: str,
    orden_id: int | None = None,
    absolute: int | None = None,
    sku: str | None = None,
    lote: str | None = None,
    stock_minimo: int | None = None,
) -> dict | None:
    cur.execute(
        "SELECT id,nombre,stock,stock_minimo,sku,lote,extra_json FROM mezcales WHERE id=%s FOR UPDATE",
        (product_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    old_stock = int(row["stock"])
    if absolute is not None:
        new_stock = max(0, int(absolute))
        real_delta = new_stock - old_stock
    else:
        new_stock = max(0, old_stock + int(delta))
        real_delta = new_stock - old_stock

    extra = json.loads(row["extra_json"] or "{}")
    if new_stock <= 0 and extra.get("availability", "available") == "available":
        extra["availability"] = "sold_out"
    elif new_stock > 0 and extra.get("availability") == "sold_out":
        extra["availability"] = "available"

    new_min = row["stock_minimo"] if stock_minimo is None else stock_minimo
    new_sku = row["sku"] if sku is None else sku
    new_lote = row["lote"] if lote is None else lote

    cur.execute(
        """UPDATE mezcales
           SET stock=%s, stock_minimo=%s, sku=%s, lote=%s, extra_json=%s
           WHERE id=%s""",
        (new_stock, new_min, new_sku, new_lote, json.dumps(extra, ensure_ascii=False), product_id),
    )
    if real_delta != 0 or tipo == "ajuste":
        cur.execute(
            """INSERT INTO inventario_movimientos
               (producto_id, tipo, cantidad, stock_anterior, stock_nuevo, motivo, actor, orden_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (product_id, tipo, real_delta, old_stock, new_stock, motivo[:250], actor, orden_id),
        )
    return {
        "id": row["id"],
        "nombre": row["nombre"],
        "stock_anterior": old_stock,
        "stock": new_stock,
        "stock_minimo": new_min,
        "delta": real_delta,
    }


def attach_inventory(app, templates, require_admin, require_write, current_session):
    @app.get("/admin/inventario", include_in_schema=False)
    def inventory_page(request: Request):
        if not current_session(request):
            return RedirectResponse("/admin/login", 303)
        return templates.TemplateResponse(
            request=request,
            name="inventory.html",
            context={"username": app.state.username},
        )

    @app.get("/api/admin/inventario", tags=["Inventario"])
    def get_inventory(admin: Annotated[dict, Depends(require_admin)]):
        with database(app) as (_, cur):
            cur.execute(
                """SELECT m.id, m.nombre, m.precio_centavos, m.imagen_url,
                          m.stock, m.stock_minimo, m.sku, m.lote, m.extra_json,
                          COALESCE((
                            SELECT SUM(oi.cantidad)
                            FROM orden_items oi
                            JOIN ordenes o ON o.id = oi.orden_id
                            WHERE oi.producto_id = m.id AND o.estado = 'pendiente'
                          ), 0) AS reservadas
                   FROM mezcales m
                   ORDER BY m.id ASC"""
            )
            rows = cur.fetchall()
            cur.execute(
                """SELECT k.id, k.producto_id, m.nombre AS producto, k.tipo, k.cantidad,
                          k.stock_anterior, k.stock_nuevo, k.motivo, k.actor, k.orden_id, k.creado_en
                   FROM inventario_movimientos k
                   JOIN mezcales m ON m.id = k.producto_id
                   ORDER BY k.id DESC LIMIT 40"""
            )
            kardex = cur.fetchall()

        items = []
        total_bottles = 0
        total_value_cents = 0
        low_stock = 0
        out_of_stock = 0
        total_reserved = 0

        for r in rows:
            extra = json.loads(r.pop("extra_json") or "{}")
            stock = int(r["stock"])
            min_stock = int(r["stock_minimo"])
            reserved = int(r["reservadas"] or 0)
            published = bool(extra.get("published", True))
            category = extra.get("category", "") or ""
            availability = extra.get("availability", "available")
            if stock <= 0:
                status = "out"
                out_of_stock += 1
            elif stock <= min_stock:
                status = "low"
                low_stock += 1
            else:
                status = "ok"
            total_bottles += stock
            total_value_cents += stock * int(r["precio_centavos"])
            total_reserved += reserved
            items.append(
                {
                    **r,
                    "stock": stock,
                    "stock_minimo": min_stock,
                    "reservadas": reserved,
                    "published": published,
                    "category": category,
                    "availability": availability,
                    "estado_stock": status,
                }
            )

        return {
            "items": items,
            "metrics": {
                "total_botellas": total_bottles,
                "valor_centavos": total_value_cents,
                "stock_bajo": low_stock,
                "agotados": out_of_stock,
                "reservadas": total_reserved,
            },
            "kardex": kardex,
        }

    @app.post("/api/admin/inventario/{product_id}/movimiento", tags=["Inventario"])
    def record_movement(
        product_id: int,
        body: StockMovementInput,
        admin: Annotated[dict, Depends(require_write)],
    ):
        delta = 0
        absolute = None
        if body.tipo == "entrada":
            delta = body.cantidad
        elif body.tipo in {"venta", "merma"}:
            delta = -body.cantidad
        else:
            absolute = body.cantidad

        motivo = body.motivo or {
            "entrada": "Entrada de lote",
            "venta": "Venta manual / cata",
            "merma": "Merma o daño",
            "ajuste": "Ajuste de conteo físico",
        }[body.tipo]

        with database(app, write=True) as (_, cur):
            result = adjust_stock(
                cur,
                product_id,
                delta=delta,
                tipo=body.tipo,
                motivo=motivo,
                actor=app.state.username,
                absolute=absolute,
                sku=body.sku,
                lote=body.lote,
                stock_minimo=body.stock_minimo,
            )
            if not result:
                raise HTTPException(404, "Producto no encontrado.")
            audit(cur, "inventory." + body.tipo, str(product_id), app.state.username)
        app.state.catalog_cache.clear()
        return {"ok": True, **result}

    @app.patch("/api/admin/inventario/{product_id}/publicado", tags=["Inventario"])
    def toggle_published(
        product_id: int,
        body: PublishToggle,
        admin: Annotated[dict, Depends(require_write)],
    ):
        with database(app, write=True) as (_, cur):
            cur.execute("SELECT extra_json FROM mezcales WHERE id=%s FOR UPDATE", (product_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Producto no encontrado.")
            extra = json.loads(row["extra_json"] or "{}")
            extra["published"] = body.published
            cur.execute(
                "UPDATE mezcales SET extra_json=%s WHERE id=%s",
                (json.dumps(extra, ensure_ascii=False), product_id),
            )
            audit(cur, "inventory.publish", str(product_id), app.state.username)
        app.state.catalog_cache.clear()
        return {"ok": True, "published": body.published}

    @app.get("/api/admin/inventario/exportar", tags=["Inventario"])
    def export_csv(admin: Annotated[dict, Depends(require_admin)]):
        data = get_inventory(admin)
        buf = io.StringIO()
        buf.write("﻿")
        writer = csv.writer(buf)
        writer.writerow(
            ["ID", "SKU", "Producto", "Lote", "Categoría", "Precio MXN", "Stock", "Mínimo", "Reservadas", "Publicado"]
        )
        for item in data["items"]:
            writer.writerow(
                [
                    item["id"],
                    item["sku"],
                    item["nombre"],
                    item["lote"],
                    item["category"],
                    f"{item['precio_centavos'] / 100:.2f}",
                    item["stock"],
                    item["stock_minimo"],
                    item["reservadas"],
                    "Sí" if item["published"] else "No",
                ]
            )
        return Response(
            content=buf.getvalue().encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="inventario-valerion.csv"'},
        )
