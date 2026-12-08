"""Adaptador de meridian-orders contra un transporte HTTP simulado con datos sintéticos
(design D2). Ningún dato procede de un entorno real."""

import secrets
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest

from invoices.config import Settings
from invoices.domain import (
    OrderNotFoundError,
    OrdersApiUnavailableError,
    OrderStatus,
)
from invoices.orders_client import OrdersClient, build_http_client

BASE_URL = "https://orders.test.example"


def synthetic_order(n: int, status: str = "confirmed", **overrides: Any) -> dict[str, Any]:
    order: dict[str, Any] = {
        "id": str(uuid.UUID(int=n + 1)),
        "customer_name": f"Cliente Ficticio {n}",
        "customer_email": f"cliente{n}@ficticio.example",
        "total_amount": "100.00",
        "currency": "EUR",
        "status": status,
        "created_at": "2026-12-01T09:00:00Z",
        "updated_at": "2026-12-01T10:00:00Z",
    }
    order.update(overrides)
    return order


Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler, *, batch_max_orders: int = 1000) -> OrdersClient:
    http = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))
    return OrdersClient(http, batch_max_orders=batch_max_orders)


def paged_handler(
    orders_by_status: dict[str, list[dict[str, Any]]], requests: list[httpx.Request]
) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        status = request.url.params["status"]
        limit = int(request.url.params["limit"])
        offset = int(request.url.params["offset"])
        items = orders_by_status.get(status, [])
        return httpx.Response(
            200, json={"items": items[offset : offset + limit], "total": len(items)}
        )

    return handler


def test_get_order_ok_drops_email() -> None:
    payload = synthetic_order(1)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/api/orders/{payload['id']}"
        return httpx.Response(200, json=payload)

    order = make_client(handler).get_order(uuid.UUID(payload["id"]))

    assert order.id == uuid.UUID(payload["id"])
    assert order.customer_name == "Cliente Ficticio 1"
    assert order.total_amount == Decimal("100.00")
    assert order.status is OrderStatus.CONFIRMED
    assert order.updated_at.utcoffset() is not None
    assert not hasattr(order, "customer_email")


def test_get_order_accepts_numeric_amount_and_naive_utc_datetime() -> None:
    payload = synthetic_order(1, total_amount=10.05, updated_at="2026-12-01T23:30:00")
    order = make_client(lambda _: httpx.Response(200, json=payload)).get_order(
        uuid.UUID(payload["id"])
    )
    assert order.total_amount == Decimal("10.05")
    assert order.updated_at.isoformat() == "2026-12-01T23:30:00+00:00"


def test_get_order_404() -> None:
    order_id = uuid.uuid4()
    with pytest.raises(OrderNotFoundError):
        make_client(lambda _: httpx.Response(404, json={"detail": "x"})).get_order(order_id)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(500, text="boom"),
        lambda _: httpx.Response(503),
        lambda _: httpx.Response(401),
        lambda _: httpx.Response(200, text="no es json"),
        lambda _: httpx.Response(200, json=synthetic_order(1, total_amount="0.00")),
        lambda _: httpx.Response(200, json=synthetic_order(1, total_amount="-5.00")),
        lambda _: httpx.Response(200, json=synthetic_order(1, total_amount="1.234")),
        lambda _: httpx.Response(200, json=synthetic_order(1, customer_name="")),
        lambda _: httpx.Response(200, json=synthetic_order(1, customer_name=None)),
        lambda _: httpx.Response(200, json=synthetic_order(1, status="lost")),
        lambda _: httpx.Response(200, json=synthetic_order(1, currency="euro")),
    ],
)
def test_get_order_unavailable_or_invalid(handler: Handler) -> None:
    with pytest.raises(OrdersApiUnavailableError) as excinfo:
        make_client(handler).get_order(uuid.uuid4())
    # Mensaje genérico: nunca el cuerpo de la respuesta ni datos del cliente.
    assert "boom" not in str(excinfo.value)
    assert "Cliente Ficticio" not in str(excinfo.value)


def test_get_order_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    with pytest.raises(OrdersApiUnavailableError):
        make_client(handler).get_order(uuid.uuid4())


def test_get_order_with_other_order_id_is_invalid() -> None:
    payload = synthetic_order(1)
    with pytest.raises(OrdersApiUnavailableError):
        make_client(lambda _: httpx.Response(200, json=payload)).get_order(uuid.uuid4())


def test_iter_invoiceable_pages_through_both_statuses() -> None:
    requests: list[httpx.Request] = []
    confirmed = [synthetic_order(n) for n in range(250)]
    shipped = [synthetic_order(1000 + n, status="shipped") for n in range(3)]
    client = make_client(paged_handler({"confirmed": confirmed, "shipped": shipped}, requests))

    orders = list(client.iter_invoiceable())

    assert len(orders) == 253
    assert {o.status for o in orders} == {OrderStatus.CONFIRMED, OrderStatus.SHIPPED}
    statuses = [r.url.params["status"] for r in requests]
    assert statuses == ["confirmed", "confirmed", "confirmed", "shipped"]
    assert [r.url.params["offset"] for r in requests] == ["0", "100", "200", "0"]
    assert all(r.url.params["limit"] == "100" for r in requests)
    for request in requests:
        assert request.url.path == "/api/orders"
        assert "customer_email" not in request.url.params
        assert request.url.params["status"] not in {"pending", "cancelled"}


def test_iter_invoiceable_respects_batch_cap() -> None:
    requests: list[httpx.Request] = []
    confirmed = [synthetic_order(n) for n in range(150)]
    shipped = [synthetic_order(1000 + n, status="shipped") for n in range(50)]
    client = make_client(
        paged_handler({"confirmed": confirmed, "shipped": shipped}, requests), batch_max_orders=120
    )

    orders = list(client.iter_invoiceable())

    assert len(orders) == 120
    assert all(r.url.params["status"] == "confirmed" for r in requests)


def test_iter_invoiceable_stops_on_empty_page() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "total": 999})

    assert list(make_client(handler).iter_invoiceable()) == []
    assert len(requests) == 2


def test_iter_invoiceable_rejects_item_with_other_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [synthetic_order(1, "pending")], "total": 1})

    with pytest.raises(OrdersApiUnavailableError):
        list(make_client(handler).iter_invoiceable())


def test_iter_invoiceable_invalid_page() -> None:
    with pytest.raises(OrdersApiUnavailableError):
        list(make_client(lambda _: httpx.Response(200, json={"rows": []})).iter_invoiceable())


# 3.2 · credencial opcional


def _captured_headers(settings: Settings) -> httpx.Headers:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=synthetic_order(1))

    with build_http_client(settings, transport=httpx.MockTransport(handler)) as http:
        OrdersClient(http, batch_max_orders=1).get_order(uuid.UUID(int=2))
    return seen[0].headers


def test_bearer_sent_only_when_configured() -> None:
    token = secrets.token_urlsafe(32)
    with_token = Settings(orders_api_url=BASE_URL, orders_api_token=token)
    without = Settings(orders_api_url=BASE_URL)

    assert _captured_headers(with_token)["authorization"] == f"Bearer {token}"
    assert "authorization" not in _captured_headers(without)


def test_http_client_uses_configured_url_and_timeout() -> None:
    with build_http_client(Settings(orders_api_url=BASE_URL)) as http:
        assert str(http.base_url) == BASE_URL
        assert http.timeout.read == 5.0


def test_unconfigured_url_fails_as_unavailable() -> None:
    with build_http_client(Settings()) as http:
        client = OrdersClient(http, batch_max_orders=1)
        with pytest.raises(OrdersApiUnavailableError, match="no está configurada"):
            client.get_order(uuid.uuid4())
