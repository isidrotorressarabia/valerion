"""Trusted origins and integration settings loaded once per application."""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from collections.abc import Mapping
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def _cents(raw: str | None, default: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        val = int((Decimal(str(raw).strip()) * 100).quantize(Decimal("1")))
        return max(0, val)
    except (InvalidOperation, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    production: bool
    origin: str
    hosts: tuple[str, ...]
    webhook_secret: str = field(repr=False)
    collector_id: str
    smtp_email: str
    smtp_password: str = field(repr=False)
    edge_secret: str = field(repr=False)
    proxy_hops: int = 0
    notify_email: str = ""
    consent_required: bool = False
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    brevo_api_key: str = field(default="", repr=False)
    brevo_sender_name: str = "Valerion"
    shipping_cost_cents: int = 0
    free_shipping_cents: int = 200000

    @classmethod
    def load(cls, config: Mapping[str, str]) -> "Settings":
        environment = config.get("APP_ENV", "development")
        if environment not in {"development", "production", "test"}:
            raise RuntimeError("APP_ENV debe ser development, test o production.")
        production = environment == "production"
        raw = (
            config.get("PUBLIC_BASE_URL") or config.get("RENDER_EXTERNAL_URL") or ""
        ).strip().rstrip("/")
        if production and not raw:
            raise RuntimeError(
                "Configura PUBLIC_BASE_URL con el origen HTTPS de la tienda."
            )
        origin = raw or "http://127.0.0.1:8000"
        parts = urlsplit(origin)
        if (
            not parts.hostname
            or parts.username
            or parts.password
            or parts.path
            or parts.query
            or parts.fragment
            or parts.scheme not in ({"https"} if production else {"https", "http"})
        ):
            raise RuntimeError(
                "PUBLIC_BASE_URL debe contener únicamente el origen permitido."
            )
        hosts = {
            parts.hostname,
            *(
                s.strip()
                for s in config.get("ALLOWED_HOSTS", "").split(",")
                if s.strip()
            ),
        }
        if not production:
            hosts.update({"localhost", "127.0.0.1", "testserver"})
        if any("*" in host or "/" in host or ":" in host for host in hosts):
            raise RuntimeError("ALLOWED_HOSTS requiere nombres de host explícitos.")
        secret = (config.get("MERCADOPAGO_WEBHOOK_SECRET") or "").strip()
        collector = (config.get("MERCADOPAGO_COLLECTOR_ID") or "").strip()
        if (config.get("MERCADOPAGO_ACCESS_TOKEN") or "").strip() and (
            not secret or not collector.isdecimal()
        ):
            raise RuntimeError(
                "Configura firma de webhook e identificador del vendedor para activar Mercado Pago."
            )
        edge_secret = config.get("EDGE_SHARED_SECRET", "")
        if edge_secret and len(edge_secret) < 32:
            raise RuntimeError("EDGE_SHARED_SECRET requiere al menos 32 caracteres.")
        try:
            hops = int(config.get("PROXY_HOPS", "0") or 0)
        except ValueError:
            raise RuntimeError("PROXY_HOPS debe ser un entero entre 0 y 5.") from None
        if not 0 <= hops <= 5:
            raise RuntimeError("PROXY_HOPS debe ser un entero entre 0 y 5.")
        smtp_host = (config.get("SMTP_HOST") or "smtp.gmail.com").strip()
        try:
            smtp_port = int(config.get("SMTP_PORT") or 465)
        except ValueError:
            smtp_port = 465
        sender_email = (
            config.get("BREVO_SENDER_EMAIL") or config.get("SMTP_EMAIL") or ""
        ).strip()
        return cls(
            production,
            origin,
            tuple(sorted(hosts)),
            secret,
            collector,
            sender_email,
            config.get("SMTP_PASSWORD", "").strip(),
            edge_secret,
            proxy_hops=hops,
            notify_email=config.get("NOTIFY_EMAIL", "").strip(),
            consent_required=config.get(
                "REQUIRE_LEGAL_CONSENT", "true" if production else "false"
            ).lower()
            == "true",
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            brevo_api_key=(config.get("BREVO_API_KEY") or "").strip(),
            brevo_sender_name=(config.get("BREVO_SENDER_NAME") or "Valerion").strip(),
            shipping_cost_cents=_cents(config.get("SHIPPING_COST_MXN"), 0),
            free_shipping_cents=_cents(config.get("FREE_SHIPPING_MXN"), 200000),
        )


def database_dsn(url: str, production: bool) -> str:
    if not url:
        raise RuntimeError("Configura DATABASE_URL.")
    try:
        info = conninfo_to_dict(url)
    except Exception:
        raise RuntimeError("DATABASE_URL tiene un formato inválido.") from None
    if not production:
        return url
    if info.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
        raise RuntimeError("La conexión de producción necesita TLS.")
    # Preserve legacy Neon DSNs, strengthen server certificate and hostname checks.
    return make_conninfo(
        url, sslmode="verify-full", sslrootcert=info.get("sslrootcert", "system")
    )