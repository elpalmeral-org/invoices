"""Dominio puro de facturas: reglas, importes, fechas, numeración y datos ficticios."""

import ast
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from invoices.domain import (
    FICTITIOUS_FIELDS,
    POC_LEGEND,
    VAT_RATE,
    OperationDateBasis,
    Order,
    OrderNotInvoiceableError,
    OrderStatus,
    UnsupportedCurrencyError,
    compute_amounts,
    ensure_invoiceable,
    fictitious_recipient,
    format_number,
    issue_date,
    operation_date,
    prepare_invoice,
    series_for,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "invoices"


def make_order(
    *,
    status: OrderStatus = OrderStatus.CONFIRMED,
    currency: str = "EUR",
    total_amount: str = "100.00",
    updated_at: datetime = datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    order_id: uuid.UUID | None = None,
) -> Order:
    return Order(
        id=order_id or uuid.uuid4(),
        customer_name="Cliente Ficticio 1",
        total_amount=Decimal(total_amount),
        currency=currency,
        status=status,
        updated_at=updated_at,
    )


# 2.1 · facturables


@pytest.mark.parametrize("status", [OrderStatus.CONFIRMED, OrderStatus.SHIPPED])
def test_confirmed_and_shipped_are_invoiceable(status: OrderStatus) -> None:
    ensure_invoiceable(make_order(status=status))


@pytest.mark.parametrize("status", [OrderStatus.PENDING, OrderStatus.CANCELLED])
def test_pending_and_cancelled_are_not_invoiceable(status: OrderStatus) -> None:
    order = make_order(status=status)
    with pytest.raises(OrderNotInvoiceableError) as excinfo:
        ensure_invoiceable(order)
    assert status.value in str(excinfo.value)
    assert str(order.id) in str(excinfo.value)
    assert "Cliente Ficticio" not in str(excinfo.value)


def test_non_euro_currency_is_rejected() -> None:
    with pytest.raises(UnsupportedCurrencyError) as excinfo:
        ensure_invoiceable(make_order(currency="USD"))
    assert "USD" in str(excinfo.value)


# 2.2 · importes


@pytest.mark.parametrize(
    ("base", "vat", "total"),
    [
        ("10.05", "2.11", "12.16"),
        ("100.00", "21.00", "121.00"),
        ("0.01", "0.00", "0.01"),
        ("0.03", "0.01", "0.04"),  # 0,0063 → 0,01
        ("0.50", "0.11", "0.61"),  # 0,105 → 0,11: mitad hacia arriba, no al par
        ("9999999999.99", "2100000000.00", "12099999999.99"),  # 2 099 999 999,9979
    ],
)
def test_compute_amounts(base: str, vat: str, total: str) -> None:
    amounts = compute_amounts(Decimal(base))
    assert amounts.taxable_base == Decimal(base)
    assert amounts.vat_rate == Decimal("21.00") == VAT_RATE
    assert amounts.vat_amount == Decimal(vat)
    assert amounts.total == Decimal(total)
    assert amounts.vat_amount.as_tuple().exponent == -2


# 2.3 · fecha de operación


def test_operation_date_of_confirmed_order_crosses_day_in_madrid() -> None:
    order = make_order(
        status=OrderStatus.CONFIRMED, updated_at=datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    )
    assert operation_date(order) == (date(2026, 12, 2), OperationDateBasis.CONFIRMATION)


def test_operation_date_of_shipped_order_is_the_shipment() -> None:
    order = make_order(
        status=OrderStatus.SHIPPED, updated_at=datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    )
    assert operation_date(order) == (date(2026, 12, 5), OperationDateBasis.SHIPMENT)


def test_operation_date_rejects_non_invoiceable_status() -> None:
    with pytest.raises(OrderNotInvoiceableError):
        operation_date(make_order(status=OrderStatus.PENDING))


# 2.4 · numeración, serie y datos ficticios


def test_format_number() -> None:
    assert format_number("POC2026", 42) == "POC2026-000042"


def test_series_and_issue_date_follow_madrid_on_new_year_eve() -> None:
    # 23:30 UTC del 31/12 ya es 1/1 en Madrid (UTC+1 en invierno).
    instant = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    assert series_for(instant) == "POC2027"
    assert issue_date(instant) == date(2027, 1, 1)
    before = datetime(2026, 12, 31, 22, 59, tzinfo=UTC)
    assert series_for(before) == "POC2026"


def test_series_requires_aware_datetime() -> None:
    with pytest.raises(ValueError, match="zona horaria"):
        series_for(datetime(2026, 1, 1))  # sin tzinfo: es lo que se prueba


def test_fictitious_recipient_is_stable_and_visibly_fake() -> None:
    order_id = uuid.uuid4()
    first = fictitious_recipient(order_id)
    assert first == fictitious_recipient(order_id)
    tax_id, address = first
    assert tax_id.startswith("FICT-")
    assert address.startswith("FICT-")
    assert "FICTICIO" in address
    assert fictitious_recipient(uuid.uuid4()) != first


def test_prepare_invoice_uses_meridian_data_and_marks_fictitious() -> None:
    order = make_order(status=OrderStatus.SHIPPED, total_amount="10.05")
    issued_at = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

    new = prepare_invoice(order, issued_at)

    assert new.order_id == order.id
    assert new.series == "POC2026"
    assert new.issue_date == date(2026, 12, 8)
    assert new.operation_date == date(2026, 12, 1)
    assert new.operation_date_basis is OperationDateBasis.SHIPMENT
    assert new.recipient.name == order.customer_name
    assert (new.recipient.tax_id, new.recipient.address) == fictitious_recipient(order.id)
    assert new.description == f"Pedido Meridian {order.id}"
    assert new.amounts == compute_amounts(Decimal("10.05"))
    assert new.currency == "EUR"
    assert "recipient.tax_id" in FICTITIOUS_FIELDS
    assert "issuer.name" in FICTITIOUS_FIELDS
    assert "recipient.name" not in FICTITIOUS_FIELDS
    assert POC_LEGEND == "Documento ficticio de PoC — sin validez fiscal"


def test_prepare_invoice_rejects_non_invoiceable() -> None:
    with pytest.raises(OrderNotInvoiceableError):
        prepare_invoice(make_order(status=OrderStatus.CANCELLED), datetime.now(UTC))


# 2.5 · fronteras (corpus/01-engineering-standards.md §4)

_FORBIDDEN = {"httpx", "sqlalchemy", "fastapi", "starlette", "requests"}


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules


@pytest.mark.parametrize("module", ["domain.py", "service.py", "document.py"])
def test_domain_and_service_do_no_io(module: str) -> None:
    path = SRC / module
    assert not _imported_roots(path) & _FORBIDDEN
    # Tampoco por la puerta de atrás: los adaptadores (que sí importan httpx o SQLAlchemy) no se
    # importan desde el dominio ni desde el servicio; llegan inyectados.
    adapters = {"invoices.orders_client", "invoices.repository", "invoices.models", "invoices.db"}
    assert not _imported_modules(path) & adapters
