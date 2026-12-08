"""Configuración por variables de entorno (prefijo INVOICES_)."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INVOICES_")

    # En Kubernetes llega desde el Secret que genera CloudNativePG (clave "uri").
    # Por defecto, SQLite en memoria para desarrollo y tests.
    database_url: str = "sqlite+pysqlite:///:memory:"
    environment: str = "local"

    # meridian-orders (poc-invoices, design D2). La URL llega por ConfigMap en cada entorno; la
    # credencial, opcional (hoy meridian-orders no la exige), por External Secrets desde 1Password.
    orders_api_url: str | None = None
    orders_api_token: SecretStr | None = None
    # Tope de pedidos por lote de emisión, para acotar la duración de la petición.
    batch_max_orders: int = Field(default=1000, ge=1)

    # Tokens bearer por rol (design D7), por External Secrets. Sin valor, el rol no se puede
    # obtener: la API falla cerrada (401).
    issuer_token: SecretStr | None = None
    reader_token: SecretStr | None = None

    # Emisor ficticio de la PoC (design D6): dato C1, nunca un NIF o domicilio reales.
    issuer_name: str = "Meridian Demo PoC S.L. (FICTICIO)"
    issuer_tax_id: str = "FICT-B00000000"
    issuer_address: str = "FICT- Calle de la Demo 1, 28000 Madrid (FICTICIO)"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def normalize_database_url(url: str) -> str:
    """CloudNativePG entrega `postgresql://…`; SQLAlchemy necesita el driver psycopg 3."""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url
