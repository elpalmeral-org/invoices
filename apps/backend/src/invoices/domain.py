"""Dominio de facturas (poc-invoices): reglas, importes, fechas, numeración y datos ficticios.

Puro (corpus/01-engineering-standards.md §4): sin I/O, sin httpx, sin SQLAlchemy, sin FastAPI.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
# Tipo general del IVA (Ley 37/1992, art. 90).
VAT_RATE = Decimal("21.00")
SUPPORTED_CURRENCY = "EUR"
SERIES_PREFIX = "POC"
POC_LEGEND = "Documento ficticio de PoC — sin validez fiscal"
# Campos que no existen en meridian-orders y la PoC rellena con valores ficticios (design D6).
FICTITIOUS_FIELDS = (
    "issuer.name",
    "issuer.tax_id",
    "issuer.address",
    "recipient.tax_id",
    "recipient.address",
)
_CENT = Decimal("0.01")


class OrderStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


INVOICEABLE_STATUSES = (OrderStatus.CONFIRMED, OrderStatus.SHIPPED)


class OperationDateBasis(StrEnum):
    CONFIRMATION = "confirmation"
    SHIPMENT = "shipment"


_BASIS_BY_STATUS = {
    OrderStatus.CONFIRMED: OperationDateBasis.CONFIRMATION,
    OrderStatus.SHIPPED: OperationDateBasis.SHIPMENT,
}


# Excepciones de dominio (design D9). Los mensajes solo llevan identificadores (C2), nunca datos
# del destinatario.


class InvoicesError(Exception):
    """Base de los errores de dominio de facturas."""


class OrderNotFoundError(InvoicesError):
    def __init__(self, order_id: uuid.UUID) -> None:
        super().__init__(f"El pedido {order_id} no existe en meridian-orders")
        self.order_id = order_id


class OrderNotInvoiceableError(InvoicesError):
    def __init__(self, order_id: uuid.UUID, status: OrderStatus) -> None:
        super().__init__(
            f"El pedido {order_id} está en estado '{status.value}'; "
            "solo se facturan pedidos 'confirmed' o 'shipped'"
        )
        self.order_id = order_id
        self.status = status


class UnsupportedCurrencyError(InvoicesError):
    def __init__(self, order_id: uuid.UUID, currency: str) -> None:
        super().__init__(
            f"El pedido {order_id} está en '{currency}'; solo se facturan pedidos en EUR"
        )
        self.order_id = order_id
        self.currency = currency


class InvoiceAlreadyIssuedError(InvoicesError):
    def __init__(self, order_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
        super().__init__(f"El pedido {order_id} ya tiene la factura {invoice_id}")
        self.order_id = order_id
        self.invoice_id = invoice_id


class InvoiceNotFoundError(InvoicesError):
    def __init__(self, invoice_id: uuid.UUID) -> None:
        super().__init__(f"La factura {invoice_id} no existe")
        self.invoice_id = invoice_id


class OrdersApiUnavailableError(InvoicesError):
    """meridian-orders no responde, falla o devuelve algo que no supera la validación. El mensaje
    es genérico: nunca incluye el cuerpo de la respuesta."""

    def __init__(self, reason: str = "meridian-orders no está disponible") -> None:
        super().__init__(reason)


@dataclass(frozen=True)
class Order:
    """Vista validada de un pedido de meridian-orders (sin correo: se descarta en la frontera)."""

    id: uuid.UUID
    customer_name: str
    total_amount: Decimal
    currency: str
    status: OrderStatus
    updated_at: datetime


@dataclass(frozen=True)
class Party:
    name: str
    tax_id: str
    address: str


@dataclass(frozen=True)
class Amounts:
    taxable_base: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    total: Decimal


@dataclass(frozen=True)
class NewInvoice:
    """Factura lista para numerar y guardar (el número lo asigna la persistencia)."""

    order_id: uuid.UUID
    series: str
    issue_date: date
    operation_date: date
    operation_date_basis: OperationDateBasis
    recipient: Party
    description: str
    amounts: Amounts
    currency: str


@dataclass(frozen=True)
class Invoice:
    id: uuid.UUID
    series: str
    number: int
    issue_date: date
    operation_date: date
    operation_date_basis: OperationDateBasis
    order_id: uuid.UUID
    recipient: Party
    description: str
    amounts: Amounts
    currency: str
    created_at: datetime

    @property
    def full_number(self) -> str:
        return format_number(self.series, self.number)


def ensure_invoiceable(order: Order) -> None:
    """Facturable = `confirmed` o `shipped` (design D3b) y en euros (design D3)."""
    if order.status not in INVOICEABLE_STATUSES:
        raise OrderNotInvoiceableError(order.id, order.status)
    if order.currency != SUPPORTED_CURRENCY:
        raise UnsupportedCurrencyError(order.id, order.currency)


def compute_amounts(taxable_base: Decimal) -> Amounts:
    """El `total_amount` del pedido es la base imponible; cuota redondeada mitad hacia arriba."""
    base = taxable_base.quantize(_CENT, rounding=ROUND_HALF_UP)
    vat_amount = (base * VAT_RATE / 100).quantize(_CENT, rounding=ROUND_HALF_UP)
    return Amounts(
        taxable_base=base, vat_rate=VAT_RATE, vat_amount=vat_amount, total=base + vat_amount
    )


def _madrid_date(instant: datetime) -> date:
    if instant.tzinfo is None:
        raise ValueError("Se necesita un instante con zona horaria")
    return instant.astimezone(MADRID).date()


def operation_date(order: Order) -> tuple[date, OperationDateBasis]:
    """Fecha en Madrid de la última transición del pedido (design D3b): la confirmación en un
    pedido `confirmed`, el envío en uno `shipped`."""
    basis = _BASIS_BY_STATUS.get(order.status)
    if basis is None:
        raise OrderNotInvoiceableError(order.id, order.status)
    return _madrid_date(order.updated_at), basis


def issue_date(issued_at: datetime) -> date:
    return _madrid_date(issued_at)


def series_for(issued_at: datetime) -> str:
    """Serie anual por el año de la fecha de expedición en Madrid."""
    return f"{SERIES_PREFIX}{_madrid_date(issued_at).year}"


def format_number(series: str, number: int) -> str:
    return f"{series}-{number:06d}"


def fictitious_recipient(order_id: uuid.UUID) -> tuple[str, str]:
    """NIF y domicilio ficticios, deterministas por pedido y con forma visiblemente no real
    (prefijo `FICT-`), para que nunca coincidan con un NIF válido (design D6)."""
    digest = hashlib.sha256(order_id.bytes).hexdigest()
    tax_id = f"FICT-{int(digest[:8], 16) % 100_000_000:08d}"
    street_number = int(digest[8:12], 16) % 200 + 1
    postal_code = 28001 + int(digest[12:16], 16) % 50
    address = f"FICT- Calle Ficticia {street_number}, {postal_code} Madrid (FICTICIO)"
    return tax_id, address


def prepare_invoice(order: Order, issued_at: datetime) -> NewInvoice:
    """Aplica las reglas del dominio a un pedido leído de meridian-orders. Sus datos (nombre,
    importe, moneda) mandan sobre los ficticios."""
    ensure_invoiceable(order)
    op_date, basis = operation_date(order)
    tax_id, address = fictitious_recipient(order.id)
    return NewInvoice(
        order_id=order.id,
        series=series_for(issued_at),
        issue_date=issue_date(issued_at),
        operation_date=op_date,
        operation_date_basis=basis,
        recipient=Party(name=order.customer_name, tax_id=tax_id, address=address),
        description=f"Pedido Meridian {order.id}",
        amounts=compute_amounts(order.total_amount),
        currency=order.currency,
    )
