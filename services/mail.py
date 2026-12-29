"""Cola durable de confirmaciones, tickets detallados y correos electrónicos de seguimiento.

Soporta envío vía API HTTPS de Brevo (puerto 443, compatible con el plan gratuito de Render)
y respaldo mediante SMTP SSL/STARTTLS. El envío nunca se ejecuta con una transacción abierta.
"""

import asyncio
import html
import logging
import smtplib
import ssl
from decimal import Decimal
from email.message import EmailMessage
from urllib.parse import quote

import httpx
from fastapi import FastAPI

from infrastructure import database

LOG = logging.getLogger("valerion")
MAX_ATTEMPTS = 8
INVALID_DOMAIN = "@invalid.local"  # cuentas eliminadas (anonimizadas)
BREVO_URL = "https://api.brevo.com/v3/smtp/email"

CARRIER_URLS = {
    "dhl": "https://www.dhl.com/mx-es/home/rastreo.html?tracking-id={code}",
    "estafeta": "https://cs.estafeta.com/es/Tracking/searchByGet?wayBillType=1&wayBill={code}",
    "fedex": "https://www.fedex.com/fedextrack/?trknbr={code}",
    "paquetexpress": "https://www.paquetexpress.com.mx/rastreo/{code}",
    "redpack": "https://www.redpack.com.mx/es/rastreo/?guias={code}",
    "99minutos": "https://tracking.99minutos.com/search/{code}",
}


def configured(app: FastAPI) -> bool:
    config = app.state.settings
    return bool(config.smtp_email and (getattr(config, "brevo_api_key", "") or config.smtp_password))


def _send_brevo(config, msg: EmailMessage) -> None:
    text_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    payload = {
        "sender": {
            "name": getattr(config, "brevo_sender_name", "Valerion") or "Valerion",
            "email": config.smtp_email,
        },
        "to": [{"email": str(msg["To"])}],
        "subject": str(msg["Subject"]),
    }
    if html_part is not None:
        payload["htmlContent"] = html_part.get_content()
    if text_part is not None:
        payload["textContent"] = text_part.get_content()
    elif html_part is None:
        payload["textContent"] = msg.get_content()
    if msg["Message-ID"]:
        payload["headers"] = {"Message-ID": str(msg["Message-ID"])}
    try:
        response = httpx.post(
            BREVO_URL,
            headers={
                "api-key": config.brevo_api_key,
                "accept": "application/json",
                "content-type": "application/json",
            },
            json=payload,
            timeout=httpx.Timeout(10.0, connect=4.0),
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        LOG.warning(
            "brevo_http_error status=%s body=%s",
            exc.response.status_code,
            exc.response.text[:300],
        )
        raise


def _send(config, msg: EmailMessage) -> None:
    if getattr(config, "brevo_api_key", ""):
        _send_brevo(config, msg)
        return
    host = getattr(config, "smtp_host", "smtp.gmail.com") or "smtp.gmail.com"
    port = int(getattr(config, "smtp_port", 465) or 465)
    ctx = ssl.create_default_context()
    if port == 587:
        with smtplib.SMTP(host, port, timeout=8) as smtp:
            smtp.starttls(context=ctx)
            smtp.login(config.smtp_email, config.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP_SSL(host, port, timeout=8, context=ctx) as smtp:
            smtp.login(config.smtp_email, config.smtp_password)
            smtp.send_message(msg)


def _money(cents: int) -> str:
    return f"${Decimal(cents) / 100:,.2f} MXN"


def tracking_url(carrier: str, code: str) -> str:
    c = (carrier or "").strip().lower()
    g = (code or "").strip()
    if not g:
        return ""
    for key, tpl in CARRIER_URLS.items():
        if key in c:
            return tpl.format(code=quote(g, safe=""))
    return ""


def _wrap_html(title: str, eyebrow: str, body_html: str, origin: str) -> str:
    return f"""<!doctype html>
<html lang="es-MX"><body style="margin:0;padding:24px;background:#f7f5ee;font-family:Arial,Helvetica,sans-serif;color:#193c31;">
<div style="max-width:600px;margin:0 auto;background:#fffefa;border:1px solid #dcded3;border-radius:10px;overflow:hidden;">
  <div style="background:#173f33;color:#f7f5ee;padding:24px 28px;">
    <div style="font-size:11px;letter-spacing:2.4px;text-transform:uppercase;color:#d6c4ae;">{html.escape(eyebrow)}</div>
    <h1 style="margin:8px 0 0;font-family:Georgia,serif;font-size:24px;font-weight:normal;color:#fffefa;">{html.escape(title)}</h1>
  </div>
  <div style="padding:26px 28px;font-size:14px;line-height:1.65;">
    {body_html}
    <p style="margin:24px 0 0;">
      <a href="{html.escape(origin)}/cuenta" style="display:inline-block;background:#173f33;color:#fffefa;text-decoration:none;padding:12px 20px;border-radius:6px;font-weight:bold;font-size:13px;">Ver mi pedido en Valerion →</a>
    </p>
  </div>
  <div style="padding:16px 28px;background:#f2efe6;border-top:1px solid #dcded3;font-size:11px;color:#6a716b;">
    Valerion Mezcal · El tiempo, hecho carácter.<br>Solo para mayores de 18 años. Disfruta con moderación.
  </div>
</div></body></html>"""


def send_plain(app: FastAPI, to: str, subject: str, body: str) -> bool:
    """Envío inmediato en texto plano (ideal para enlaces de verificación o recuperación)."""
    config = app.state.settings
    if not configured(app) or to.endswith(INVALID_DOMAIN):
        return False
    msg = EmailMessage()
    msg["From"] = config.smtp_email
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        _send(config, msg)
    except (OSError, smtplib.SMTPException, httpx.HTTPError):
        LOG.warning("correo_no_enviado asunto=%s", subject[:60])
        return False
    return True


def send_branded(
    app: FastAPI,
    to: str,
    subject: str,
    text_body: str,
    html_body: str,
    message_id: str | None = None,
) -> bool:
    """Envío inmediato multipart (texto + HTML editorial Valerion)."""
    config = app.state.settings
    if not configured(app) or to.endswith(INVALID_DOMAIN):
        return False
    msg = EmailMessage()
    msg["From"] = config.smtp_email
    msg["To"] = to
    msg["Subject"] = subject
    if message_id:
        msg["Message-ID"] = message_id
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    try:
        _send(config, msg)
    except (OSError, smtplib.SMTPException, httpx.HTTPError):
        LOG.warning("correo_no_enviado asunto=%s", subject[:60])
        return False
    return True


def _load_order_for_mail(app: FastAPI, order_id: int) -> tuple[dict | None, list[dict]]:
    with database(app) as (_, cur):
        cur.execute(
            """SELECT o.id, o.producto_nombre, o.monto_centavos, o.costo_envio_centavos,
                      o.estado, o.pago_id, o.paqueteria, o.guia_rastreo, o.notas_envio,
                      o.creado_en, c.email, c.nombre
               FROM ordenes o
               JOIN clientes c ON c.id = o.cliente_id
               WHERE o.id = %s""",
            (order_id,),
        )
        order = cur.fetchone()
        if not order:
            return None, []
        cur.execute(
            """SELECT producto_nombre, cantidad, precio_unitario_centavos
               FROM orden_items WHERE orden_id = %s ORDER BY id""",
            (order_id,),
        )
        items = cur.fetchall()
    if not items:
        subtotal = max(0, int(order["monto_centavos"]) - int(order.get("costo_envio_centavos") or 0))
        items = [
            {
                "producto_nombre": order["producto_nombre"] or "Mezcal Valerion",
                "cantidad": 1,
                "precio_unitario_centavos": subtotal or int(order["monto_centavos"]),
            }
        ]
    return order, items


def deliver(app: FastAPI, order_id: int) -> None:
    """Envía el ticket de compra detallado al confirmarse el pago (con cola durable)."""
    config = app.state.settings
    if not configured(app):
        return
    with database(app) as (_, cur):
        cur.execute(
            """UPDATE correo_pendiente SET intentos=intentos+1,reservado_hasta=now()+interval '3 minutes'
               WHERE orden_id=%s AND enviado_en IS NULL
                 AND (reservado_hasta IS NULL OR reservado_hasta<now()) RETURNING orden_id""",
            (order_id,),
        )
        if not cur.fetchone():
            return
    order, items = _load_order_for_mail(app, order_id)
    sent = False
    skip = order is None or order["email"].endswith(INVALID_DOMAIN)
    if not skip:
        total_cents = int(order["monto_centavos"])
        shipping_cents = int(order.get("costo_envio_centavos") or 0)
        subtotal_cents = max(0, total_cents - shipping_cents)
        lines_txt = "\n".join(
            f"  - {it['cantidad']}x {it['producto_nombre']} ({_money(int(it['precio_unitario_centavos']) * int(it['cantidad']))})"
            for it in items
        )
        text_body = (
            f"Hola {order['nombre']},\n\n"
            f"Confirmamos tu pago de {_money(total_cents)} por tu orden #{order_id}.\n\n"
            f"TICKET DE COMPRA DETALLADO\n"
            f"Folio: #{order_id}\n"
            f"Referencia Mercado Pago: {order.get('pago_id') or 'Confirmado'}\n"
            f"Artículos:\n{lines_txt}\n"
            f"Subtotal: {_money(subtotal_cents)}\n"
            f"Envío: {'Gratis' if shipping_cents == 0 else _money(shipping_cents)}\n"
            f"Total pagado: {_money(total_cents)}\n\n"
            f"Puedes consultar tu ticket y seguir el estatus de tu envío en {config.origin}/cuenta\n\n"
            f"Valerion"
        )
        rows_html = "".join(
            f"<tr><td style='padding:8px 0;border-bottom:1px solid #ecebe2;'>{int(it['cantidad'])}× {html.escape(it['producto_nombre'])}</td>"
            f"<td style='padding:8px 0;border-bottom:1px solid #ecebe2;text-align:right;'>{_money(int(it['precio_unitario_centavos']) * int(it['cantidad']))}</td></tr>"
            for it in items
        )
        body_html = (
            f"<p>Hola <strong>{html.escape(order['nombre'])}</strong>,</p>"
            f"<p>Confirmamos tu pago y comenzaremos a preparar tu pedido con empaque protegido.</p>"
            f"<div style='background:#f7f5ee;border:1px solid #dcded3;border-radius:8px;padding:16px;margin:18px 0;'>"
            f"<div style='font-size:11px;letter-spacing:1.6px;text-transform:uppercase;color:#9b6c43;margin-bottom:8px;'>Ticket de compra · Orden #{order_id}</div>"
            f"<table style='width:100%;border-collapse:collapse;font-size:13px;'>{rows_html}"
            f"<tr><td style='padding:8px 0;color:#6a716b;'>Subtotal</td><td style='padding:8px 0;text-align:right;'>{_money(subtotal_cents)}</td></tr>"
            f"<tr><td style='padding:4px 0;color:#6a716b;'>Envío</td><td style='padding:4px 0;text-align:right;'>{'Gratis' if shipping_cents == 0 else _money(shipping_cents)}</td></tr>"
            f"<tr><td style='padding:10px 0 0;font-weight:bold;font-size:15px;'>Total pagado</td><td style='padding:10px 0 0;text-align:right;font-weight:bold;font-size:15px;color:#173f33;'>{_money(total_cents)}</td></tr>"
            f"</table>"
            f"<p style='margin:10px 0 0;font-size:12px;color:#6a716b;'>Referencia de pago: {html.escape(str(order.get('pago_id') or 'Aprobado'))}</p>"
            f"</div>"
            f"<p style='font-size:12px;color:#6a716b;'>Te avisaremos por correo cuando tu pedido entre en preparación y cuando salga con número de guía.</p>"
        )
        msg = EmailMessage()
        msg["From"] = config.smtp_email
        msg["To"] = order["email"]
        msg["Subject"] = f"Valerion · Pago confirmado y ticket de tu orden #{order_id}"
        msg["Message-ID"] = f"<valerion-orden-{order_id}@{config.smtp_email.split('@')[-1]}>"
        msg.set_content(text_body)
        msg.add_alternative(
            _wrap_html(f"Pago confirmado · Orden #{order_id}", "VALERION · TICKET DE COMPRA", body_html, config.origin),
            subtype="html",
        )
        try:
            _send(config, msg)
            sent = True
        except (OSError, smtplib.SMTPException, httpx.HTTPError):
            LOG.warning("confirmacion_correo_pendiente orden=%s", order_id)
    with database(app) as (_, cur):
        if sent or skip:
            cur.execute(
                "UPDATE correo_pendiente SET enviado_en=now(),reservado_hasta=NULL WHERE orden_id=%s",
                (order_id,),
            )
        else:
            cur.execute(
                """UPDATE correo_pendiente SET reservado_hasta=NULL,
                   proximo_intento=now()+make_interval(mins=>LEAST(power(2,intentos)::int,720))
                   WHERE orden_id=%s""",
                (order_id,),
            )


def retry_pending(app: FastAPI, limit: int = 20) -> int:
    """Reintenta confirmaciones vencidas. Seguro con varias instancias gracias al arrendamiento."""
    if not configured(app):
        return 0
    with database(app) as (_, cur):
        cur.execute(
            """SELECT orden_id FROM correo_pendiente
               WHERE enviado_en IS NULL AND intentos<%s AND proximo_intento<=now()
                 AND (reservado_hasta IS NULL OR reservado_hasta<now())
               ORDER BY proximo_intento LIMIT %s""",
            (MAX_ATTEMPTS, limit),
        )
        ids = [r["orden_id"] for r in cur.fetchall()]
    for order_id in ids:
        deliver(app, order_id)
    return len(ids)


async def worker(app: FastAPI, interval: int = 120) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(retry_pending, app)
        except Exception:
            LOG.exception("mail_worker_error")


def notify_shipped(app: FastAPI, order_id: int) -> None:
    if not configured(app):
        return
    order, items = _load_order_for_mail(app, order_id)
    if not order or order["estado"] != "enviada":
        return
    carrier = order.get("paqueteria") or "Paquetería asignada"
    guide = order.get("guia_rastreo") or ""
    notes = order.get("notas_envio") or ""
    url = tracking_url(carrier, guide)
    summary = ", ".join(f"{it['cantidad']}× {it['producto_nombre']}" for it in items)
    text_body = (
        f"Hola {order['nombre']},\n\n"
        f"Tu orden #{order_id} ({summary}) ya va en camino.\n\n"
        f"Paquetería: {carrier}\n"
        + (f"Número de guía: {guide}\n" if guide else "")
        + (f"Rastrear paquete: {url}\n" if url else "")
        + (f"Notas de envío: {notes}\n" if notes else "")
        + "\nLa entrega es exclusiva para personas mayores de 18 años; podría solicitarse identificación oficial.\n"
        + f"Consulta los detalles en {app.state.settings.origin}/cuenta\n\nValerion"
    )
    track_box = (
        f"<div style='background:#f7f5ee;border:1px solid #dcded3;border-radius:8px;padding:16px;margin:18px 0;'>"
        f"<div style='font-size:11px;letter-spacing:1.6px;text-transform:uppercase;color:#9b6c43;margin-bottom:6px;'>Datos de rastreo</div>"
        f"<p style='margin:4px 0;'><strong>Paquetería:</strong> {html.escape(carrier)}</p>"
        + (f"<p style='margin:4px 0;'><strong>Número de guía:</strong> <code style='background:#fff;padding:3px 8px;border:1px solid #dcded3;border-radius:4px;'>{html.escape(guide)}</code></p>" if guide else "")
        + (f"<p style='margin:10px 0 0;'><a href='{html.escape(url)}' style='color:#9b6c43;font-weight:bold;'>Rastrear envío en línea ↗</a></p>" if url else "")
        + (f"<p style='margin:8px 0 0;font-size:12px;color:#6a716b;'>{html.escape(notes)}</p>" if notes else "")
        + "</div>"
    )
    body_html = (
        f"<p>Hola <strong>{html.escape(order['nombre'])}</strong>,</p>"
        f"<p>Tu pedido <strong>#{order_id}</strong> ({html.escape(summary)}) ya salió rumbo a tu domicilio.</p>"
        f"{track_box}"
        f"<p style='font-size:12px;color:#6a716b;'>La entrega es exclusiva para mayores de 18 años con identificación oficial vigente.</p>"
    )
    send_branded(
        app,
        order["email"],
        f"Valerion · Tu orden #{order_id} va en camino",
        text_body,
        _wrap_html(f"Tu pedido #{order_id} va en camino", "VALERION · SEGUIMIENTO DE ENVÍO", body_html, app.state.settings.origin),
    )


def notify_status_change(app: FastAPI, order_id: int, estado: str) -> None:
    """Envía correos de seguimiento para estados en_preparacion, entregada y cancelada."""
    if not configured(app) or estado not in {"en_preparacion", "entregada", "cancelada"}:
        return
    order, items = _load_order_for_mail(app, order_id)
    if not order:
        return
    summary = ", ".join(f"{it['cantidad']}× {it['producto_nombre']}" for it in items)
    copy = {
        "en_preparacion": (
            f"Valerion · Estamos preparando tu orden #{order_id}",
            "Tu pedido está en preparación",
            f"Estamos alistando y protegiendo tus botellas ({summary}) para su despacho. En cuanto la paquetería recolecte tu paquete te enviaremos el número de guía.",
        ),
        "entregada": (
            f"Valerion · Tu orden #{order_id} fue entregada",
            "¡Tu pedido fue entregado!",
            f"Confirmamos la entrega de tu orden #{order_id} ({summary}). Esperamos que disfrutes el ritual Valerion con calma y buena compañía.",
        ),
        "cancelada": (
            f"Valerion · Actualización de tu orden #{order_id}",
            "Tu pedido fue cancelado",
            f"Te informamos que tu orden #{order_id} ({summary}) ha sido cancelada. Si tienes alguna duda, contáctanos desde nuestra tienda.",
        ),
    }[estado]
    subject, heading, message = copy
    text_body = f"Hola {order['nombre']},\n\n{message}\n\nConsulta el detalle en {app.state.settings.origin}/cuenta\n\nValerion"
    body_html = f"<p>Hola <strong>{html.escape(order['nombre'])}</strong>,</p><p>{html.escape(message)}</p>"
    send_branded(
        app,
        order["email"],
        subject,
        text_body,
        _wrap_html(heading, "VALERION · SEGUIMIENTO DE PEDIDO", body_html, app.state.settings.origin),
    )


def notify_low_stock(app: FastAPI, product_name: str, stock: int, stock_minimo: int) -> None:
    """Avisa al administrador cuando un producto alcanza su umbral de stock bajo."""
    config = app.state.settings
    if not config.notify_email or not configured(app):
        return
    estado = "AGOTADO (0 botellas)" if stock <= 0 else f"Stock bajo ({stock} botellas; mínimo {stock_minimo})"
    send_plain(
        app,
        config.notify_email,
        f"Valerion · Alerta de inventario: {product_name}",
        f"Alerta automática de inventario en Valerion:\n\n"
        f"Producto: {product_name}\n"
        f"Estado actual: {estado}\n\n"
        f"Registra una entrada de lote en {config.origin}/admin/inventario",
    )


def notify_owner(app: FastAPI, order_id: int) -> None:
    """Avisa al dueño de un pago confirmado, sin transacción abierta durante el SMTP."""
    config = app.state.settings
    if not config.notify_email or not configured(app):
        return
    with database(app) as (_, cur):
        cur.execute(
            "SELECT id,estado,producto_nombre,monto_centavos FROM ordenes WHERE id=%s",
            (order_id,),
        )
        order = cur.fetchone()
    if not order:
        return
    total = Decimal(order["monto_centavos"]) / 100
    revisar = " (REVISAR: orden cancelada)" if order["estado"] == "cancelada" else ""
    if not send_plain(
        app,
        config.notify_email,
        f"Valerion · Pago recibido, orden #{order_id}{revisar}",
        f"Pago de ${total:.2f} MXN por {order['producto_nombre']}.\n"
        f"Orden #{order_id}, estado: {order['estado']}. Revísala en {config.origin}/admin/ventas",
    ):
        LOG.warning("aviso_dueno_fallido orden=%s", order_id)