"""Adaptador HTTP de meridian-orders (design D2).

Solo consume `GET /api/orders/{id}` y `GET /api/orders?status=…` de su OpenAPI 0.1.0. La
respuesta es entrada externa (corpus/02-security-baseline.md §3): se valida antes de llegar al
dominio, y el correo del cliente (C3) no se declara, así que se descarta en la frontera.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from invoices.config import Settings
from invoices.domain import (
    INVOICEABLE_STATUSES,
    Order,
    OrderNotFoundError,
    OrdersApiUnavailableError,
    OrderStatus,
)

TIMEOUT_SECONDS = 5.0
PAGE_SIZE = 100


class _OrderPayload(BaseModel):
    # extra="ignore": tolera campos aditivos del servicio vecino (y descarta customer_email).
    model_config = ConfigDict(extra="ignore")

    id: uuid.UUID
    customer_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    total_amount: Annotated[Decimal, Field(gt=0, decimal_places=2)]
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    status: OrderStatus
    updated_at: datetime

    def to_domain(self) -> Order:
        # meridian-orders guarda en UTC; si un entorno lo serializa sin zona, se interpreta UTC.
        updated_at = self.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        return Order(
            id=self.id,
            customer_name=self.customer_name,
            total_amount=self.total_amount,
            currency=self.currency,
            status=self.status,
            updated_at=updated_at,
        )


class _OrderPage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[_OrderPayload]
    total: Annotated[int, Field(ge=0)]


def build_http_client(
    settings: Settings, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """Cliente síncrono con la URL del entorno, *timeout* de 5 s y sin reintentos. La credencial
    se envía solo si está configurada (hoy meridian-orders no la exige). Sin URL configurada, el
    cliente se crea igual y cada llamada falla con OrdersApiUnavailableError."""
    headers = {}
    if settings.orders_api_token is not None:
        headers["Authorization"] = f"Bearer {settings.orders_api_token.get_secret_value()}"
    return httpx.Client(
        base_url=settings.orders_api_url or "",
        timeout=TIMEOUT_SECONDS,
        headers=headers,
        transport=transport,
    )


class OrdersClient:
    def __init__(self, http: httpx.Client, *, batch_max_orders: int) -> None:
        self._http = http
        self._batch_max_orders = batch_max_orders

    def get_order(self, order_id: uuid.UUID) -> Order:
        response = self._request(f"/api/orders/{order_id}")
        if response.status_code == httpx.codes.NOT_FOUND:
            raise OrderNotFoundError(order_id)
        order = self._parse(_OrderPayload, response).to_domain()
        if order.id != order_id:
            raise OrdersApiUnavailableError("meridian-orders devolvió un pedido distinto")
        return order

    def iter_invoiceable(self) -> Iterator[Order]:
        """Pedidos `confirmed` y después `shipped` (el filtro admite un solo estado), página a
        página hasta `total`, con tope de `batch_max_orders`. Nunca filtra por correo (C3 en la
        URL)."""
        yielded = 0
        for status in INVOICEABLE_STATUSES:
            offset = 0
            while yielded < self._batch_max_orders:
                params = {"status": status.value, "limit": PAGE_SIZE, "offset": offset}
                page = self._parse(_OrderPage, self._request("/api/orders", params=params))
                for item in page.items:
                    if item.status is not status:
                        raise OrdersApiUnavailableError(
                            "meridian-orders devolvió un pedido con otro estado"
                        )
                    if yielded >= self._batch_max_orders:
                        return
                    yielded += 1
                    yield item.to_domain()
                offset += len(page.items)
                if not page.items or offset >= page.total:
                    break

    def _request(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        if not self._http.base_url.host:
            raise OrdersApiUnavailableError("La URL de meridian-orders no está configurada")
        try:
            response = self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise OrdersApiUnavailableError() from exc
        if response.status_code != httpx.codes.NOT_FOUND and response.is_error:
            raise OrdersApiUnavailableError(f"meridian-orders respondió {response.status_code}")
        return response

    @staticmethod
    def _parse[M: BaseModel](model: type[M], response: httpx.Response) -> M:
        try:
            return model.model_validate_json(response.content)
        except ValidationError:
            # Sin el cuerpo ni el detalle de validación, ni siquiera encadenado (`from None`): el
            # error de Pydantic lleva los valores de entrada, que pueden ser datos C3 del cliente.
            raise OrdersApiUnavailableError(
                "meridian-orders devolvió una respuesta no válida"
            ) from None
