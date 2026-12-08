"""Servicio de aplicación de facturas (design D1): lee el pedido por el puerto de pedidos, aplica
el dominio y persiste por el repositorio. Los adaptadores llegan inyectados; este módulo no hace
I/O por sí mismo (corpus/01-engineering-standards.md §4).

Logs y trazas solo con identificadores (C2): nunca nombre, NIF ni domicilio del destinatario
(corpus/03-data-classification.md §2).
"""

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from opentelemetry import trace

from invoices.domain import (
    Invoice,
    InvoiceAlreadyIssuedError,
    NewInvoice,
    Order,
    UnsupportedCurrencyError,
    prepare_invoice,
)

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


class OrdersPort(Protocol):
    def get_order(self, order_id: uuid.UUID) -> Order: ...

    def iter_invoiceable(self) -> Iterable[Order]: ...


class InvoiceStore(Protocol):
    def issue(self, new: NewInvoice, *, created_at: datetime) -> Invoice: ...

    def get(self, invoice_id: uuid.UUID) -> Invoice: ...

    def list(self, *, limit: int, offset: int) -> tuple[list[Invoice], int]: ...


class SkipReason(StrEnum):
    ALREADY_INVOICED = "already_invoiced"
    UNSUPPORTED_CURRENCY = "unsupported_currency"


@dataclass(frozen=True)
class Skipped:
    order_id: uuid.UUID
    reason: SkipReason


@dataclass(frozen=True)
class BatchResult:
    issued: list[Invoice] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class InvoiceService:
    def __init__(
        self,
        orders: OrdersPort,
        store: InvoiceStore,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._orders = orders
        self._store = store
        self._clock = clock

    def issue_invoice(self, order_id: uuid.UUID) -> Invoice:
        with tracer.start_as_current_span("meridian.invoices.issue") as span:
            span.set_attribute("invoices.order_id", str(order_id))
            # La lectura del pedido ocurre antes de abrir la transacción (design D4).
            order = self._fetch_order(order_id)
            invoice = self._issue(order)
            span.set_attribute("invoices.number", invoice.full_number)
            return invoice

    def issue_invoiceable(self) -> BatchResult:
        """Factura los pedidos `confirmed` y `shipped` aún sin factura. Un pedido que aparece en
        los dos listados (cambió de estado durante el lote) queda como `already_invoiced`."""
        result = BatchResult()
        with tracer.start_as_current_span("meridian.invoices.issue_invoiceable") as span:
            for order in self._orders.iter_invoiceable():
                try:
                    result.issued.append(self._issue(order))
                except InvoiceAlreadyIssuedError:
                    result.skipped.append(Skipped(order.id, SkipReason.ALREADY_INVOICED))
                except UnsupportedCurrencyError:
                    result.skipped.append(Skipped(order.id, SkipReason.UNSUPPORTED_CURRENCY))
            span.set_attribute("invoices.issued_count", len(result.issued))
        logger.info(
            "Lote de facturación: %d emitidas, %d omitidas",
            len(result.issued),
            len(result.skipped),
        )
        return result

    def get_invoice(self, invoice_id: uuid.UUID) -> Invoice:
        return self._store.get(invoice_id)

    def list_invoices(self, *, limit: int, offset: int) -> tuple[list[Invoice], int]:
        return self._store.list(limit=limit, offset=offset)

    def _fetch_order(self, order_id: uuid.UUID) -> Order:
        with tracer.start_as_current_span("meridian.invoices.fetch_order") as span:
            span.set_attribute("invoices.order_id", str(order_id))
            return self._orders.get_order(order_id)

    def _issue(self, order: Order) -> Invoice:
        issued_at = self._clock()
        invoice = self._store.issue(prepare_invoice(order, issued_at), created_at=issued_at)
        logger.info("Factura %s emitida para el pedido %s", invoice.full_number, order.id)
        return invoice
