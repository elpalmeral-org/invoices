"""Modelos SQLAlchemy (poc-invoices, design D5).

`migrations/env.py` importa este módulo para que Alembic vea las tablas registradas en
`Base.metadata` (autogenerate).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Integer, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from invoices.db import Base


class InvoiceSeries(Base):
    """Contador de cada serie anual: se bloquea y se incrementa en la misma transacción que
    inserta la factura (design D4), así que un *rollback* lo devuelve y no deja huecos."""

    __tablename__ = "invoice_series"

    series: Mapped[str] = mapped_column(String(16), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer)


class Invoice(Base):
    """Factura emitida, inmutable. Los campos `recipient_*` son C3
    (corpus/03-data-classification.md §1): nunca en logs, trazas ni listados."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_invoices_order_id"),
        UniqueConstraint("series", "number", name="uq_invoices_series_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    series: Mapped[str] = mapped_column(String(16))
    number: Mapped[int] = mapped_column(Integer)
    issue_date: Mapped[date] = mapped_column(Date)
    operation_date: Mapped[date] = mapped_column(Date)
    operation_date_basis: Mapped[str] = mapped_column(String(16))
    order_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    recipient_name: Mapped[str] = mapped_column(String(200))
    recipient_tax_id: Mapped[str] = mapped_column(String(32))
    recipient_address: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(200))
    taxable_base: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    vat_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
