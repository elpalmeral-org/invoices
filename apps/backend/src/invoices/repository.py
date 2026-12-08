"""Repositorio SQLAlchemy de facturas (design D4): numeración correlativa sin huecos y una sola
factura por pedido. Solo consultas parametrizadas; el motor usa `hide_parameters=True`, así que un
error de base de datos nunca lleva los valores (C3) en su mensaje."""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from invoices import models
from invoices.domain import (
    Amounts,
    Invoice,
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
    InvoicesError,
    NewInvoice,
    OperationDateBasis,
    Party,
)

logger = logging.getLogger(__name__)


class SqlInvoiceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def issue(self, new: NewInvoice, *, created_at: datetime) -> Invoice:
        """Asigna número e inserta en una única transacción. Si algo falla, el *rollback* devuelve
        también el contador de la serie: sin huecos."""
        retried = False
        while True:
            try:
                return self._issue_once(new, created_at)
            except SQLAlchemyError as exc:
                self._session.rollback()
                if isinstance(exc, IntegrityError):
                    # Carrera con otra emisión: UNIQUE(order_id) la resuelve la base de datos.
                    existing = self._existing_invoice_id(new.order_id)
                    if existing is not None:
                        raise InvoiceAlreadyIssuedError(new.order_id, existing) from None
                    # Otra transacción creó a la vez la fila de la serie (PK): se reintenta una vez.
                    if not retried:
                        retried = True
                        continue
                logger.exception("No se pudo guardar la factura del pedido %s", new.order_id)
                raise

    def get(self, invoice_id: uuid.UUID) -> Invoice:
        row = self._session.get(models.Invoice, invoice_id)
        if row is None:
            raise InvoiceNotFoundError(invoice_id)
        return _to_domain(row)

    def list(self, *, limit: int, offset: int) -> tuple[list[Invoice], int]:
        rows = self._session.scalars(
            select(models.Invoice)
            .order_by(
                models.Invoice.created_at.desc(),
                models.Invoice.series.desc(),
                models.Invoice.number.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        total = self._session.scalar(select(func.count()).select_from(models.Invoice)) or 0
        return [_to_domain(row) for row in rows], total

    def _issue_once(self, new: NewInvoice, created_at: datetime) -> Invoice:
        session = self._session
        try:
            existing = self._existing_invoice_id(new.order_id)
            if existing is not None:
                raise InvoiceAlreadyIssuedError(new.order_id, existing)
            # Bloquea la fila de la serie (SELECT … FOR UPDATE; en SQLite, el bloqueo de escritura
            # de la propia base) hasta el commit.
            counter = session.scalar(
                select(models.InvoiceSeries)
                .where(models.InvoiceSeries.series == new.series)
                .with_for_update()
            )
            if counter is None:
                counter = models.InvoiceSeries(series=new.series, last_number=0)
                session.add(counter)
            counter.last_number += 1
            row = models.Invoice(
                id=uuid.uuid4(),
                series=new.series,
                number=counter.last_number,
                issue_date=new.issue_date,
                operation_date=new.operation_date,
                operation_date_basis=new.operation_date_basis.value,
                order_id=new.order_id,
                recipient_name=new.recipient.name,
                recipient_tax_id=new.recipient.tax_id,
                recipient_address=new.recipient.address,
                description=new.description,
                taxable_base=new.amounts.taxable_base,
                vat_rate=new.amounts.vat_rate,
                vat_amount=new.amounts.vat_amount,
                total=new.amounts.total,
                currency=new.currency,
                created_at=created_at,
            )
            session.add(row)
            session.commit()
        except InvoicesError:
            session.rollback()
            raise
        return _to_domain(row)

    def _existing_invoice_id(self, order_id: uuid.UUID) -> uuid.UUID | None:
        return self._session.scalar(
            select(models.Invoice.id).where(models.Invoice.order_id == order_id)
        )


def _to_domain(row: models.Invoice) -> Invoice:
    created_at = row.created_at
    if created_at.tzinfo is None:  # SQLite no guarda la zona; se escribe siempre en UTC
        created_at = created_at.replace(tzinfo=UTC)
    return Invoice(
        id=row.id,
        series=row.series,
        number=row.number,
        issue_date=row.issue_date,
        operation_date=row.operation_date,
        operation_date_basis=OperationDateBasis(row.operation_date_basis),
        order_id=row.order_id,
        recipient=Party(
            name=row.recipient_name, tax_id=row.recipient_tax_id, address=row.recipient_address
        ),
        description=row.description,
        amounts=Amounts(
            taxable_base=row.taxable_base,
            vat_rate=row.vat_rate,
            vat_amount=row.vat_amount,
            total=row.total,
        ),
        currency=row.currency,
        created_at=created_at,
    )
