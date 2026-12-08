"""API `/api/invoices` de punta a punta con TestClient: meridian-orders simulado con
`httpx.MockTransport` y datos sintéticos; base de datos SQLite en memoria."""

import logging
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text

from invoices.api import get_orders_client
from invoices.api import router as invoices_router
from invoices.auth import Role, RoleGuard
from invoices.config import Settings, get_settings
from invoices.db import get_engine
from invoices.main import app
from invoices.orders_client import OrdersClient

ORDERS_URL = "https://orders.test.example"


@dataclass
class FakeMeridian:
    """meridian-orders simulado: pedidos sintéticos por id y listado por estado."""

    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    down: bool = False

    def add(self, status: str = "confirmed", **overrides: Any) -> str:
        n = len(self.orders) + 1
        order_id = str(uuid.uuid4())
        self.orders[order_id] = {
            "id": order_id,
            "customer_name": f"Cliente Ficticio {n}",
            "customer_email": f"cliente{n}@ficticio.example",
            "total_amount": "100.00",
            "currency": "EUR",
            "status": status,
            "created_at": "2026-12-01T09:00:00Z",
            "updated_at": "2026-12-01T23:30:00Z",
            **overrides,
        }
        return order_id

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectTimeout("timeout", request=request)
        if request.url.path == "/api/orders":
            wanted = request.url.params["status"]
            items = [o for o in self.orders.values() if o["status"] == wanted]
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            return httpx.Response(
                200, json={"items": items[offset : offset + limit], "total": len(items)}
            )
        order_id = request.url.path.rsplit("/", 1)[-1]
        if order_id not in self.orders:
            return httpx.Response(404, json={"detail": "Pedido no encontrado"})
        return httpx.Response(200, json=self.orders[order_id])


@dataclass
class Tokens:
    issuer: str
    reader: str

    def h(self, role: Role) -> dict[str, str]:
        token = self.issuer if role is Role.ISSUER else self.reader
        return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def meridian() -> FakeMeridian:
    return FakeMeridian()


@pytest.fixture
def tokens() -> Tokens:
    # Generados en tiempo de ejecución: nunca un literal con forma de credencial en el repo.
    return Tokens(issuer=secrets.token_urlsafe(32), reader=secrets.token_urlsafe(32))


@pytest.fixture
def api(client: TestClient, meridian: FakeMeridian, tokens: Tokens) -> Iterator[TestClient]:
    settings = Settings(
        orders_api_url=ORDERS_URL, issuer_token=tokens.issuer, reader_token=tokens.reader
    )

    def orders_client() -> Iterator[OrdersClient]:
        transport = httpx.MockTransport(meridian.handler)
        with httpx.Client(base_url=ORDERS_URL, transport=transport) as http:
            yield OrdersClient(http, batch_max_orders=settings.batch_max_orders)

    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_orders_client] = orders_client
    yield client
    app.dependency_overrides.clear()


def issue(api: TestClient, tokens: Tokens, order_id: str) -> httpx.Response:
    return api.post("/api/invoices", json={"order_id": order_id}, headers=tokens.h(Role.ISSUER))


# Emisión


@pytest.mark.parametrize(
    ("status", "basis", "op_date"),
    [("confirmed", "confirmation", "2026-12-02"), ("shipped", "shipment", "2026-12-05")],
)
def test_issue_invoice(
    api: TestClient,
    meridian: FakeMeridian,
    tokens: Tokens,
    status: str,
    basis: str,
    op_date: str,
) -> None:
    updated_at = "2026-12-01T23:30:00Z" if status == "confirmed" else "2026-12-05T10:00:00Z"
    order_id = meridian.add(status, updated_at=updated_at)

    response = issue(api, tokens, order_id)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["order_id"] == order_id
    assert body["number"].startswith("POC") and body["number"].endswith("-000001")
    assert body["operation_date"] == op_date
    assert body["operation_date_basis"] == basis
    uuid.UUID(body["id"])


def test_invoice_detail_has_full_content(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens
) -> None:
    order_id = meridian.add("confirmed", total_amount="10.05")
    invoice_id = issue(api, tokens, order_id).json()["id"]

    response = api.get(f"/api/invoices/{invoice_id}", headers=tokens.h(Role.READER))

    assert response.status_code == 200
    body = response.json()
    assert body["recipient"]["name"] == meridian.orders[order_id]["customer_name"]
    assert body["recipient"]["tax_id"].startswith("FICT-")
    assert body["recipient"]["address"].startswith("FICT-")
    assert body["issuer"]["name"] == "Meridian Demo PoC S.L. (FICTICIO)"
    assert body["description"] == f"Pedido Meridian {order_id}"
    assert (body["taxable_base"], body["vat_rate"], body["vat_amount"], body["total"]) == (
        "10.05",
        "21.00",
        "2.11",
        "12.16",
    )
    assert body["currency"] == "EUR"
    for key in ("number", "series", "issue_date", "operation_date", "operation_date_basis"):
        assert body[key]
    assert set(body["fictitious_fields"]) == {
        "issuer.name",
        "issuer.tax_id",
        "issuer.address",
        "recipient.tax_id",
        "recipient.address",
    }
    assert body["legend"] == "Documento ficticio de PoC — sin validez fiscal"
    assert "customer_email" not in response.text
    assert "ficticio.example" not in response.text


@pytest.mark.parametrize("status", ["pending", "cancelled"])
def test_non_invoiceable_order_is_409_and_consumes_no_number(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, status: str
) -> None:
    response = issue(api, tokens, meridian.add(status))
    assert response.status_code == 409
    assert status in response.json()["detail"]
    assert issue(api, tokens, meridian.add("confirmed")).json()["number"].endswith("-000001")


def test_unknown_order_is_404(api: TestClient, tokens: Tokens) -> None:
    response = issue(api, tokens, str(uuid.uuid4()))
    assert response.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [{}, {"order_id": "no-es-un-uuid"}, {"order_id": str(uuid.uuid4()), "extra": 1}],
)
def test_invalid_body_is_422_without_calling_meridian(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, payload: dict[str, Any]
) -> None:
    response = api.post("/api/invoices", json=payload, headers=tokens.h(Role.ISSUER))
    assert response.status_code == 422
    assert meridian.requests == []


def test_unsupported_currency_is_422(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens
) -> None:
    response = issue(api, tokens, meridian.add("confirmed", currency="USD"))
    assert response.status_code == 422
    assert "USD" in response.json()["detail"]


def test_meridian_down_is_502(api: TestClient, meridian: FakeMeridian, tokens: Tokens) -> None:
    order_id = meridian.add("confirmed")
    meridian.down = True
    response = issue(api, tokens, order_id)
    assert response.status_code == 502
    assert response.json() == {"detail": "meridian-orders no está disponible"}
    listing = api.get("/api/invoices", headers=tokens.h(Role.READER)).json()
    assert listing["total"] == 0


@pytest.mark.parametrize("overrides", [{"total_amount": "0.00"}, {"customer_name": None}])
def test_invalid_order_payload_is_502(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, overrides: dict[str, Any]
) -> None:
    response = issue(api, tokens, meridian.add("confirmed", **overrides))
    assert response.status_code == 502
    assert api.get("/api/invoices", headers=tokens.h(Role.READER)).json()["total"] == 0


# Una sola factura por pedido


def test_already_invoiced_is_409_with_existing_id(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens
) -> None:
    order_id = meridian.add("confirmed")
    first = issue(api, tokens, order_id).json()

    meridian.orders[order_id]["status"] = "shipped"
    second = issue(api, tokens, order_id)

    assert second.status_code == 409
    assert second.json()["invoice_id"] == first["id"]
    assert issue(api, tokens, meridian.add("confirmed")).json()["number"].endswith("-000002")


# Emisión en lote


def test_issue_invoiceable(api: TestClient, meridian: FakeMeridian, tokens: Tokens) -> None:
    invoiced = meridian.add("confirmed")
    issue(api, tokens, invoiced)
    fresh = meridian.add("confirmed")
    shipped = meridian.add("shipped")
    usd = meridian.add("shipped", currency="USD")
    meridian.add("pending")
    meridian.add("cancelled")

    response = api.post("/api/invoices/issue-invoiceable", headers=tokens.h(Role.ISSUER))

    assert response.status_code == 200
    body = response.json()
    assert [i["order_id"] for i in body["issued"]] == [fresh, shipped]
    assert all(set(i) == {"id", "number", "order_id"} for i in body["issued"])
    assert body["skipped"] == [
        {"order_id": invoiced, "reason": "already_invoiced"},
        {"order_id": usd, "reason": "unsupported_currency"},
    ]
    assert "Cliente Ficticio" not in response.text
    statuses = {r.url.params.get("status") for r in meridian.requests if r.url.params}
    assert statuses == {"confirmed", "shipped"}


def test_issue_invoiceable_empty(api: TestClient, tokens: Tokens) -> None:
    response = api.post("/api/invoices/issue-invoiceable", headers=tokens.h(Role.ISSUER))
    assert response.status_code == 200
    assert response.json() == {"issued": [], "skipped": []}


# Listado y detalle


def test_list_has_no_recipient_data(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens
) -> None:
    ids = [issue(api, tokens, meridian.add("confirmed")).json()["id"] for _ in range(3)]

    response = api.get("/api/invoices?limit=2", headers=tokens.h(Role.READER))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2
    assert {i["id"] for i in body["items"]} <= set(ids)
    assert set(body["items"][0]) == {
        "id",
        "number",
        "issue_date",
        "order_id",
        "taxable_base",
        "vat_rate",
        "vat_amount",
        "total",
        "currency",
    }
    assert "Cliente Ficticio" not in response.text
    assert "FICT-" not in response.text


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1"])
def test_list_pagination_limits(api: TestClient, tokens: Tokens, query: str) -> None:
    assert api.get(f"/api/invoices?{query}", headers=tokens.h(Role.READER)).status_code == 422


def test_unknown_invoice_is_404(api: TestClient, tokens: Tokens) -> None:
    for path in ("", "/document"):
        response = api.get(f"/api/invoices/{uuid.uuid4()}{path}", headers=tokens.h(Role.READER))
        assert response.status_code == 404


# Inmutables


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_invoices_are_immutable(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, method: str
) -> None:
    invoice = issue(api, tokens, meridian.add("confirmed")).json()
    response = api.request(
        method, f"/api/invoices/{invoice['id']}", headers=tokens.h(Role.ISSUER), json={}
    )
    assert response.status_code == 405
    after = api.get(f"/api/invoices/{invoice['id']}", headers=tokens.h(Role.READER)).json()
    assert after == invoice


# Documento


def test_document(api: TestClient, meridian: FakeMeridian, tokens: Tokens) -> None:
    order_id = meridian.add("shipped", customer_name="<script>alert('x')</script> & Cía")
    invoice = issue(api, tokens, order_id).json()

    response = api.get(f"/api/invoices/{invoice['id']}/document", headers=tokens.h(Role.READER))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'"
    )
    html = response.text
    assert "<script>" not in html
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt; &amp; Cía" in html
    assert "Documento ficticio de PoC — sin validez fiscal" in html
    assert invoice["number"] in html
    assert invoice["recipient"]["tax_id"] in html
    assert "(ficticio)" in html
    for amount in ("100.00", "21.00", "121.00"):
        assert amount in html


# Autorización


def _calls(api: TestClient) -> list[tuple[str, str, dict[str, Any] | None]]:
    some_id = uuid.uuid4()
    return [
        ("POST", "/api/invoices", {"order_id": str(some_id)}),
        ("POST", "/api/invoices/issue-invoiceable", None),
        ("GET", "/api/invoices", None),
        ("GET", f"/api/invoices/{some_id}", None),
        ("GET", f"/api/invoices/{some_id}/document", None),
    ]


@pytest.mark.parametrize("header", [None, "Bearer desconocido", "Basic dXNlcjpwYXNz"])
def test_without_valid_credential_is_401(
    api: TestClient, meridian: FakeMeridian, header: str | None
) -> None:
    headers = {"Authorization": header} if header else {}
    for method, path, body in _calls(api):
        response = api.request(method, path, json=body, headers=headers)
        assert response.status_code == 401, (method, path)
        assert response.headers["www-authenticate"] == "Bearer"
    assert meridian.requests == []


def test_reader_cannot_issue(api: TestClient, meridian: FakeMeridian, tokens: Tokens) -> None:
    order_id = meridian.add("confirmed")
    for method, path, body in _calls(api)[:2]:
        response = api.request(method, path, json=body, headers=tokens.h(Role.READER))
        assert response.status_code == 403
    assert meridian.requests == []
    assert api.get("/api/invoices", headers=tokens.h(Role.ISSUER)).json()["total"] == 0
    assert issue(api, tokens, order_id).status_code == 201  # issuer ⊇ reader para leer también


def test_unconfigured_tokens_fail_closed(client: TestClient) -> None:
    """Sin tokens configurados (por defecto), ningún token abre la API."""
    app.dependency_overrides[get_settings] = lambda: Settings(orders_api_url=ORDERS_URL)
    try:
        for token in ("", "None", secrets.token_urlsafe(16)):
            response = client.get("/api/invoices", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_every_invoices_route_declares_its_role() -> None:
    expected = {
        ("POST", "/api/invoices"): Role.ISSUER,
        ("POST", "/api/invoices/issue-invoiceable"): Role.ISSUER,
        ("GET", "/api/invoices"): Role.READER,
        ("GET", "/api/invoices/{invoice_id}"): Role.READER,
        ("GET", "/api/invoices/{invoice_id}/document"): Role.READER,
    }
    found = {}
    for route in invoices_router.routes:
        assert isinstance(route, APIRoute)
        guards = [d.call for d in route.dependant.dependencies if isinstance(d.call, RoleGuard)]
        assert len(guards) == 1, route.path
        for method in route.methods:
            found[(method, route.path)] = guards[0].role
    assert found == expected
    # Y no hay otras rutas de /api/invoices montadas en la app fuera de ese router.
    published = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/invoices")
        for method in operations
    }
    assert published == set(expected)


# Datos personales fuera de los logs (6.4)


def test_logs_have_no_recipient_data(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, caplog: pytest.LogCaptureFixture
) -> None:
    order_id = meridian.add("confirmed")
    name = meridian.orders[order_id]["customer_name"]
    with caplog.at_level(logging.DEBUG):
        body = issue(api, tokens, order_id).json()
        api.post("/api/invoices/issue-invoiceable", headers=tokens.h(Role.ISSUER))
    assert order_id in caplog.text
    for value in (name, body["recipient"]["tax_id"], body["recipient"]["address"]):
        assert value not in caplog.text


def test_insert_failure_logs_no_recipient_data(
    api: TestClient, meridian: FakeMeridian, tokens: Tokens, caplog: pytest.LogCaptureFixture
) -> None:
    order_id = meridian.add("confirmed")
    name = meridian.orders[order_id]["customer_name"]
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "CREATE TRIGGER fallo_simulado BEFORE INSERT ON invoices "
                "BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END"
            )
        )
    try:
        with caplog.at_level(logging.DEBUG), TestClient(app, raise_server_exceptions=False) as c:
            response = c.post(
                "/api/invoices", json={"order_id": order_id}, headers=tokens.h(Role.ISSUER)
            )
    finally:
        with get_engine().begin() as conn:
            conn.execute(text("DROP TRIGGER fallo_simulado"))
    assert response.status_code == 500
    assert order_id in caplog.text  # se registró el fallo, con el id del pedido (C2)
    assert name not in caplog.text
    assert "FICT-" not in caplog.text


def test_real_orders_dependency_without_url_is_502_but_reads_work(
    client: TestClient, tokens: Tokens
) -> None:
    """Sin INVOICES_ORDERS_API_URL, emitir responde 502; consultar no depende de meridian-orders."""
    app.dependency_overrides[get_settings] = lambda: Settings(
        issuer_token=tokens.issuer, reader_token=tokens.reader
    )
    try:
        response = client.post(
            "/api/invoices", json={"order_id": str(uuid.uuid4())}, headers=tokens.h(Role.ISSUER)
        )
        assert response.status_code == 502
        assert client.get("/api/invoices", headers=tokens.h(Role.READER)).status_code == 200
    finally:
        app.dependency_overrides.clear()
