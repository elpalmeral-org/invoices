"""Servicio de aplicación con dobles del cliente de pedidos y del repositorio (design D1)."""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from invoices.domain import (
    Invoice,
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
    NewInvoice,
    OperationDateBasis,
    Order,
    OrderNotFoundError,
    OrderNotInvoiceableError,
    OrdersApiUnavailableError,
    OrderStatus,
    UnsupportedCurrencyError,
)
from invoices.service import InvoiceService, SkipReason

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def order(
    status: OrderStatus = OrderStatus.CONFIRMED,
    *,
    currency: str = "EUR",
    order_id: uuid.UUID | None = None,
    n: int = 1,
) -> Order:
    return Order(
        id=order_id or uuid.uuid4(),
        customer_name=f"Cliente Ficticio {n}",
        total_amount=Decimal("100.00"),
        currency=currency,
        status=status,
        updated_at=datetime(2026, 12, 5, 10, 0, tzinfo=UTC),
    )


class FakeOrders:
    def __init__(self, *orders: Order, listing: list[Order] | None = None) -> None:
        self.by_id = {o.id: o for o in orders}
        self.listing = list(orders) if listing is None else listing
        self.calls: list[uuid.UUID] = []

    def get_order(self, order_id: uuid.UUID) -> Order:
        self.calls.append(order_id)
        if order_id not in self.by_id:
            raise OrderNotFoundError(order_id)
        return self.by_id[order_id]

    def iter_invoiceable(self) -> Iterator[Order]:
        yield from self.listing


class FakeStore:
    """Doble en memoria con las mismas garantías que el repositorio: número correlativo y una
    factura por pedido."""

    def __init__(self) -> None:
        self.invoices: dict[uuid.UUID, Invoice] = {}
        self.last: dict[str, int] = {}

    def issue(self, new: NewInvoice, *, created_at: datetime) -> Invoice:
        for existing in self.invoices.values():
            if existing.order_id == new.order_id:
                raise InvoiceAlreadyIssuedError(new.order_id, existing.id)
        number = self.last.get(new.series, 0) + 1
        self.last[new.series] = number
        invoice = Invoice(
            id=uuid.uuid4(),
            series=new.series,
            number=number,
            issue_date=new.issue_date,
            operation_date=new.operation_date,
            operation_date_basis=new.operation_date_basis,
            order_id=new.order_id,
            recipient=new.recipient,
            description=new.description,
            amounts=new.amounts,
            currency=new.currency,
            created_at=created_at,
        )
        self.invoices[invoice.id] = invoice
        return invoice

    def get(self, invoice_id: uuid.UUID) -> Invoice:
        if invoice_id not in self.invoices:
            raise InvoiceNotFoundError(invoice_id)
        return self.invoices[invoice_id]

    def list(self, *, limit: int, offset: int) -> tuple[list[Invoice], int]:
        items = sorted(self.invoices.values(), key=lambda i: i.number, reverse=True)
        return items[offset : offset + limit], len(items)


def service(orders: FakeOrders, store: FakeStore | None = None) -> InvoiceService:
    return InvoiceService(orders, store or FakeStore(), clock=lambda: NOW)


# Emisión de factura a partir de un pedido facturable


@pytest.mark.parametrize(
    ("status", "basis"),
    [
        (OrderStatus.CONFIRMED, OperationDateBasis.CONFIRMATION),
        (OrderStatus.SHIPPED, OperationDateBasis.SHIPMENT),
    ],
)
def test_issue_invoice(status: OrderStatus, basis: OperationDateBasis) -> None:
    o = order(status)
    invoice = service(FakeOrders(o)).issue_invoice(o.id)
    assert invoice.order_id == o.id
    assert invoice.full_number == "POC2026-000001"
    assert invoice.operation_date_basis is basis
    assert invoice.recipient.name == o.customer_name
    assert invoice.amounts.taxable_base == o.total_amount


@pytest.mark.parametrize("status", [OrderStatus.PENDING, OrderStatus.CANCELLED])
def test_issue_rejects_non_invoiceable_without_consuming_number(status: OrderStatus) -> None:
    store = FakeStore()
    o = order(status)
    with pytest.raises(OrderNotInvoiceableError):
        service(FakeOrders(o), store).issue_invoice(o.id)
    assert store.invoices == {}
    assert store.last == {}


def test_issue_unknown_order() -> None:
    with pytest.raises(OrderNotFoundError):
        service(FakeOrders()).issue_invoice(uuid.uuid4())


def test_issue_unsupported_currency() -> None:
    o = order(currency="USD")
    with pytest.raises(UnsupportedCurrencyError):
        service(FakeOrders(o)).issue_invoice(o.id)


def test_issue_propagates_orders_unavailable() -> None:
    class Down(FakeOrders):
        def get_order(self, order_id: uuid.UUID) -> Order:
            raise OrdersApiUnavailableError()

    store = FakeStore()
    with pytest.raises(OrdersApiUnavailableError):
        service(Down(), store).issue_invoice(uuid.uuid4())
    assert store.last == {}


# Una sola factura por pedido


def test_second_invoice_for_same_order_is_rejected() -> None:
    o = order()
    svc = service(FakeOrders(o))
    first = svc.issue_invoice(o.id)
    with pytest.raises(InvoiceAlreadyIssuedError) as excinfo:
        svc.issue_invoice(o.id)
    assert excinfo.value.invoice_id == first.id


def test_order_invoiced_as_confirmed_then_shipped_is_rejected() -> None:
    o = order(OrderStatus.CONFIRMED)
    orders = FakeOrders(o)
    svc = service(orders)
    first = svc.issue_invoice(o.id)
    orders.by_id[o.id] = replace(o, status=OrderStatus.SHIPPED)
    with pytest.raises(InvoiceAlreadyIssuedError) as excinfo:
        svc.issue_invoice(o.id)
    assert excinfo.value.invoice_id == first.id


# Emisión en lote


def test_batch_with_confirmed_and_shipped() -> None:
    already = order(OrderStatus.CONFIRMED, n=1)
    fresh = order(OrderStatus.CONFIRMED, n=2)
    shipped = order(OrderStatus.SHIPPED, n=3)
    store = FakeStore()
    service(FakeOrders(already), store).issue_invoice(already.id)

    result = service(FakeOrders(already, fresh, shipped), store).issue_invoiceable()

    assert [i.order_id for i in result.issued] == [fresh.id, shipped.id]
    assert [(s.order_id, s.reason) for s in result.skipped] == [
        (already.id, SkipReason.ALREADY_INVOICED)
    ]
    assert [i.full_number for i in result.issued] == ["POC2026-000002", "POC2026-000003"]


def test_batch_order_in_both_listings_gets_one_invoice() -> None:
    o = order(OrderStatus.CONFIRMED)
    moved = replace(o, status=OrderStatus.SHIPPED)
    result = service(FakeOrders(listing=[o, moved])).issue_invoiceable()
    assert [i.order_id for i in result.issued] == [o.id]
    assert [(s.order_id, s.reason) for s in result.skipped] == [(o.id, SkipReason.ALREADY_INVOICED)]


def test_batch_skips_unsupported_currency_and_issues_the_rest() -> None:
    usd = order(currency="USD", n=1)
    eur = order(n=2)
    result = service(FakeOrders(usd, eur)).issue_invoiceable()
    assert [i.order_id for i in result.issued] == [eur.id]
    assert [(s.order_id, s.reason) for s in result.skipped] == [
        (usd.id, SkipReason.UNSUPPORTED_CURRENCY)
    ]


def test_batch_empty() -> None:
    result = service(FakeOrders()).issue_invoiceable()
    assert result.issued == []
    assert result.skipped == []


def test_get_and_list_delegate_to_store() -> None:
    o = order()
    svc = service(FakeOrders(o))
    invoice = svc.issue_invoice(o.id)
    assert svc.get_invoice(invoice.id) == invoice
    assert svc.list_invoices(limit=10, offset=0) == ([invoice], 1)


# Observabilidad sin C3 (5.2, 6.4)


def _c3(invoice: Invoice) -> tuple[str, str, str]:
    return invoice.recipient.name, invoice.recipient.tax_id, invoice.recipient.address


def test_spans_carry_only_c2(spans: InMemorySpanExporter) -> None:
    o = order(OrderStatus.SHIPPED)
    svc = service(FakeOrders(o, order(n=2)))
    invoice = svc.issue_invoice(o.id)
    batch = svc.issue_invoiceable()

    finished = {s.name: s for s in spans.get_finished_spans()}
    assert set(finished) == {
        "meridian.invoices.issue",
        "meridian.invoices.fetch_order",
        "meridian.invoices.issue_invoiceable",
    }
    issue_attrs = dict(finished["meridian.invoices.issue"].attributes or {})
    assert issue_attrs == {
        "invoices.order_id": str(o.id),
        "invoices.number": invoice.full_number,
    }
    assert dict(finished["meridian.invoices.fetch_order"].attributes or {}) == {
        "invoices.order_id": str(o.id)
    }
    batch_attrs = dict(finished["meridian.invoices.issue_invoiceable"].attributes or {})
    assert batch_attrs == {"invoices.issued_count": 1}

    dumped = " ".join(str(s.to_json()) for s in spans.get_finished_spans())
    for value in (*_c3(invoice), *_c3(batch.issued[0])):
        assert value not in dumped


def test_failed_issue_span_has_no_c3(spans: InMemorySpanExporter) -> None:
    o = order()
    svc = service(FakeOrders(o))
    svc.issue_invoice(o.id)
    with pytest.raises(InvoiceAlreadyIssuedError):
        svc.issue_invoice(o.id)
    dumped = " ".join(str(s.to_json()) for s in spans.get_finished_spans())
    assert o.customer_name not in dumped


def test_logs_carry_only_ids(caplog: pytest.LogCaptureFixture) -> None:
    o = order(OrderStatus.SHIPPED)
    with caplog.at_level(logging.DEBUG):
        invoice = service(FakeOrders(o)).issue_invoice(o.id)
    assert invoice.full_number in caplog.text
    assert str(o.id) in caplog.text
    for value in _c3(invoice):
        assert value not in caplog.text
