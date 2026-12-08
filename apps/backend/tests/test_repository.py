"""Persistencia transaccional: numeración sin huecos, una factura por pedido (design D4)."""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from invoices import models, repository
from invoices.db import Base
from invoices.domain import (
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
    NewInvoice,
    OperationDateBasis,
    Party,
    compute_amounts,
)
from invoices.repository import SqlInvoiceRepository

BACKEND = Path(__file__).resolve().parents[1]
ISSUED_AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        hide_parameters=True,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        yield session


def new_invoice(
    order_id: uuid.UUID | None = None,
    *,
    series: str = "POC2026",
    basis: OperationDateBasis = OperationDateBasis.SHIPMENT,
) -> NewInvoice:
    order_id = order_id or uuid.uuid4()
    return NewInvoice(
        order_id=order_id,
        series=series,
        issue_date=date(2026, 12, 8),
        operation_date=date(2026, 12, 5),
        operation_date_basis=basis,
        recipient=Party(
            name="Cliente Ficticio 7", tax_id="FICT-00000007", address="FICT- Calle Ficticia 7"
        ),
        description=f"Pedido Meridian {order_id}",
        amounts=compute_amounts(Decimal("10.05")),
        currency="EUR",
    )


def test_issue_persists_every_field(session: Session) -> None:
    repo = SqlInvoiceRepository(session)
    draft = new_invoice(basis=OperationDateBasis.CONFIRMATION)

    invoice = repo.issue(draft, created_at=ISSUED_AT)

    assert invoice.full_number == "POC2026-000001"
    stored = repo.get(invoice.id)
    assert stored == invoice
    assert stored.operation_date_basis is OperationDateBasis.CONFIRMATION
    assert stored.recipient == draft.recipient
    assert stored.amounts == draft.amounts
    assert stored.created_at == ISSUED_AT


def test_numbers_are_consecutive_per_series(session: Session) -> None:
    session.add(models.InvoiceSeries(series="POC2026", last_number=41))
    session.commit()
    repo = SqlInvoiceRepository(session)

    numbers = [repo.issue(new_invoice(), created_at=ISSUED_AT).full_number for _ in range(2)]
    first_2027 = repo.issue(new_invoice(series="POC2027"), created_at=ISSUED_AT).full_number

    assert numbers == ["POC2026-000042", "POC2026-000043"]
    assert first_2027 == "POC2027-000001"


def test_second_invoice_for_same_order_is_rejected_without_consuming_number(
    session: Session,
) -> None:
    repo = SqlInvoiceRepository(session)
    order_id = uuid.uuid4()
    first = repo.issue(new_invoice(order_id), created_at=ISSUED_AT)

    with pytest.raises(InvoiceAlreadyIssuedError) as excinfo:
        repo.issue(new_invoice(order_id), created_at=ISSUED_AT)

    assert excinfo.value.invoice_id == first.id
    assert repo.issue(new_invoice(), created_at=ISSUED_AT).number == 2
    assert session.scalar(select(models.InvoiceSeries.last_number)) == 2


def test_race_on_same_order_leaves_no_gap(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La comprobación previa no ve la factura de la otra petición (carrera): la inserción falla
    por UNIQUE(order_id) después de asignar número, el *rollback* lo devuelve y el perdedor
    recibe InvoiceAlreadyIssuedError."""
    repo = SqlInvoiceRepository(session)
    order_id = uuid.uuid4()
    winner = repo.issue(new_invoice(order_id), created_at=ISSUED_AT)

    original = SqlInvoiceRepository._existing_invoice_id
    calls = {"n": 0}

    def blind_first_check(self: SqlInvoiceRepository, oid: uuid.UUID) -> uuid.UUID | None:
        calls["n"] += 1
        return None if calls["n"] == 1 else original(self, oid)

    monkeypatch.setattr(SqlInvoiceRepository, "_existing_invoice_id", blind_first_check)
    with pytest.raises(InvoiceAlreadyIssuedError) as excinfo:
        repo.issue(new_invoice(order_id), created_at=ISSUED_AT)

    assert excinfo.value.invoice_id == winner.id
    assert repo.issue(new_invoice(), created_at=ISSUED_AT).number == 2
    assert session.scalar(select(text("count(*)")).select_from(models.Invoice)) == 2


def test_insert_failure_rolls_back_number_and_hides_parameters(
    engine: Engine, session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """Un fallo de inserción no deja hueco ni vuelca los valores (C3) en el log (6.4)."""
    repo = SqlInvoiceRepository(session)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TRIGGER fallo_simulado BEFORE INSERT ON invoices "
                "BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END"
            )
        )
    draft = new_invoice()

    with caplog.at_level(logging.DEBUG), pytest.raises(IntegrityError):
        repo.issue(draft, created_at=ISSUED_AT)

    assert str(draft.order_id) in caplog.text
    for c3 in (draft.recipient.name, draft.recipient.tax_id, draft.recipient.address):
        assert c3 not in caplog.text
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER fallo_simulado"))
    assert repo.issue(new_invoice(), created_at=ISSUED_AT).number == 1


def test_get_unknown_invoice(session: Session) -> None:
    with pytest.raises(InvoiceNotFoundError):
        SqlInvoiceRepository(session).get(uuid.uuid4())


def test_list_newest_first_with_pagination(session: Session) -> None:
    repo = SqlInvoiceRepository(session)
    issued = [
        repo.issue(new_invoice(), created_at=ISSUED_AT + timedelta(minutes=n)) for n in range(5)
    ]

    items, total = repo.list(limit=2, offset=1)

    assert total == 5
    assert [i.id for i in items] == [issued[3].id, issued[2].id]


def test_naive_datetimes_from_sqlite_are_read_as_utc(session: Session) -> None:
    repo = SqlInvoiceRepository(session)
    invoice = repo.issue(new_invoice(), created_at=ISSUED_AT)
    session.expire_all()
    assert repo.get(invoice.id).created_at.tzinfo is not None


def test_immutable_dataclass_cannot_be_changed(session: Session) -> None:
    invoice = SqlInvoiceRepository(session).issue(new_invoice(), created_at=ISSUED_AT)
    with pytest.raises(AttributeError):
        invoice.number = 99  # type: ignore[misc]
    assert replace(invoice, number=99).number == 99  # copia, el original no cambia
    assert invoice.number == 1


def test_repository_logs_issue_without_c3(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    draft = new_invoice()
    with caplog.at_level(logging.DEBUG, logger=repository.__name__):
        SqlInvoiceRepository(session).issue(draft, created_at=ISSUED_AT)
    assert draft.recipient.name not in caplog.text


# 4.1 · migración


def _alembic(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_migration_matches_models_and_downgrades(tmp_path: Path) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'm.db'}"
    cfg = _alembic(url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "head")
        assert {"invoices", "invoice_series"} <= set(inspect(engine).get_table_names())
        uniques = {
            tuple(u["column_names"]) for u in inspect(engine).get_unique_constraints("invoices")
        }
        assert {("order_id",), ("series", "number")} <= uniques
        command.check(cfg)  # el modelo y la migración no divergen
        command.downgrade(cfg, "base")
        assert not {"invoices", "invoice_series"} & set(inspect(engine).get_table_names())
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()
