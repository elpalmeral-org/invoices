"""Router `/api/invoices` (poc-invoices). Solo traduce HTTP ⇄ dominio: valida la entrada,
resuelve la autorización y traduce las excepciones de dominio a HTTP (design D9). Sin lógica de
negocio (corpus/01-engineering-standards.md §4).
"""

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from invoices.auth import Role, require_role
from invoices.config import Settings, get_settings
from invoices.db import get_session
from invoices.document import render_invoice_document
from invoices.domain import (
    FICTITIOUS_FIELDS,
    POC_LEGEND,
    Invoice,
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
    InvoicesError,
    OperationDateBasis,
    OrderNotFoundError,
    OrderNotInvoiceableError,
    OrdersApiUnavailableError,
    Party,
    UnsupportedCurrencyError,
)
from invoices.orders_client import OrdersClient, build_http_client
from invoices.repository import SqlInvoiceRepository
from invoices.service import BatchResult, InvoiceService, SkipReason

router = APIRouter(prefix="/api/invoices", tags=["invoices"])

ISSUER = [Depends(require_role(Role.ISSUER))]
READER = [Depends(require_role(Role.READER))]


# Dependencias: los adaptadores concretos se inyectan aquí, no en el servicio (design D1).


def get_orders_client(settings: Settings = Depends(get_settings)) -> Iterator[OrdersClient]:
    with build_http_client(settings) as http:
        yield OrdersClient(http, batch_max_orders=settings.batch_max_orders)


def get_invoice_service(
    orders: OrdersClient = Depends(get_orders_client),
    session: Session = Depends(get_session),
) -> InvoiceService:
    return InvoiceService(orders, SqlInvoiceRepository(session))


def get_issuer(settings: Settings = Depends(get_settings)) -> Party:
    return Party(
        name=settings.issuer_name, tax_id=settings.issuer_tax_id, address=settings.issuer_address
    )


Service = Annotated[InvoiceService, Depends(get_invoice_service)]
Issuer = Annotated[Party, Depends(get_issuer)]


# Esquemas


class IssueInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID


class PartyOut(BaseModel):
    name: str
    tax_id: str
    address: str


class InvoiceOut(BaseModel):
    """Factura completa (RD 1619/2012 art. 6). Contiene datos C3 del destinatario."""

    id: uuid.UUID
    number: str
    series: str
    issue_date: date
    operation_date: date
    operation_date_basis: OperationDateBasis
    order_id: uuid.UUID
    issuer: PartyOut
    recipient: PartyOut
    description: str
    taxable_base: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    total: Decimal
    currency: str
    fictitious_fields: list[str]
    legend: str

    @classmethod
    def build(cls, invoice: Invoice, issuer: Party) -> InvoiceOut:
        return cls(
            id=invoice.id,
            number=invoice.full_number,
            series=invoice.series,
            issue_date=invoice.issue_date,
            operation_date=invoice.operation_date,
            operation_date_basis=invoice.operation_date_basis,
            order_id=invoice.order_id,
            issuer=PartyOut(name=issuer.name, tax_id=issuer.tax_id, address=issuer.address),
            recipient=PartyOut(
                name=invoice.recipient.name,
                tax_id=invoice.recipient.tax_id,
                address=invoice.recipient.address,
            ),
            description=invoice.description,
            taxable_base=invoice.amounts.taxable_base,
            vat_rate=invoice.amounts.vat_rate,
            vat_amount=invoice.amounts.vat_amount,
            total=invoice.amounts.total,
            currency=invoice.currency,
            fictitious_fields=list(FICTITIOUS_FIELDS),
            legend=POC_LEGEND,
        )


class InvoiceSummaryOut(BaseModel):
    """Fila del listado: solo C2, sin datos del destinatario."""

    id: uuid.UUID
    number: str
    issue_date: date
    order_id: uuid.UUID
    taxable_base: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    total: Decimal
    currency: str

    @classmethod
    def build(cls, invoice: Invoice) -> InvoiceSummaryOut:
        return cls(
            id=invoice.id,
            number=invoice.full_number,
            issue_date=invoice.issue_date,
            order_id=invoice.order_id,
            taxable_base=invoice.amounts.taxable_base,
            vat_rate=invoice.amounts.vat_rate,
            vat_amount=invoice.amounts.vat_amount,
            total=invoice.amounts.total,
            currency=invoice.currency,
        )


class InvoiceListOut(BaseModel):
    items: list[InvoiceSummaryOut]
    total: int


class IssuedOut(BaseModel):
    id: uuid.UUID
    number: str
    order_id: uuid.UUID


class SkippedOut(BaseModel):
    order_id: uuid.UUID
    reason: SkipReason


class BatchOut(BaseModel):
    issued: list[IssuedOut]
    skipped: list[SkippedOut]

    @classmethod
    def build(cls, result: BatchResult) -> BatchOut:
        return cls(
            issued=[
                IssuedOut(id=i.id, number=i.full_number, order_id=i.order_id) for i in result.issued
            ],
            skipped=[SkippedOut(order_id=s.order_id, reason=s.reason) for s in result.skipped],
        )


# Rutas: cada una declara su rol (corpus/02-security-baseline.md §4). Sin PUT, PATCH ni DELETE:
# las facturas son inmutables (405).


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=ISSUER)
def issue_invoice(body: IssueInvoiceRequest, service: Service, issuer: Issuer) -> InvoiceOut:
    return InvoiceOut.build(service.issue_invoice(body.order_id), issuer)


@router.post("/issue-invoiceable", dependencies=ISSUER)
def issue_invoiceable(service: Service) -> BatchOut:
    return BatchOut.build(service.issue_invoiceable())


@router.get("", dependencies=READER)
def list_invoices(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvoiceListOut:
    items, total = service.list_invoices(limit=limit, offset=offset)
    return InvoiceListOut(items=[InvoiceSummaryOut.build(i) for i in items], total=total)


@router.get("/{invoice_id}", dependencies=READER)
def get_invoice(invoice_id: uuid.UUID, service: Service, issuer: Issuer) -> InvoiceOut:
    return InvoiceOut.build(service.get_invoice(invoice_id), issuer)


@router.get("/{invoice_id}/document", response_class=HTMLResponse, dependencies=READER)
def get_invoice_document(invoice_id: uuid.UUID, service: Service, issuer: Issuer) -> Response:
    body = render_invoice_document(service.get_invoice(invoice_id), issuer)
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )


# Errores de dominio → HTTP (design D9). Los mensajes solo llevan identificadores (C2).

_STATUS_BY_ERROR: dict[type[InvoicesError], int] = {
    OrderNotFoundError: status.HTTP_404_NOT_FOUND,
    InvoiceNotFoundError: status.HTTP_404_NOT_FOUND,
    OrderNotInvoiceableError: status.HTTP_409_CONFLICT,
    InvoiceAlreadyIssuedError: status.HTTP_409_CONFLICT,
    UnsupportedCurrencyError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    OrdersApiUnavailableError: status.HTTP_502_BAD_GATEWAY,
}


def invoices_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, InvoicesError):  # pragma: no cover (solo se registra para InvoicesError)
        raise exc
    code = _STATUS_BY_ERROR.get(type(exc), status.HTTP_500_INTERNAL_SERVER_ERROR)
    content: dict[str, str] = {"detail": str(exc)}
    if isinstance(exc, OrdersApiUnavailableError):
        content = {"detail": "meridian-orders no está disponible"}
    if isinstance(exc, InvoiceAlreadyIssuedError):
        content["invoice_id"] = str(exc.invoice_id)
    return JSONResponse(content, status_code=code)
