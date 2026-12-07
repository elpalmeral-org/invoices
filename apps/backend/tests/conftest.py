from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from invoices.db import Base, get_engine
from invoices.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    engine = get_engine()  # SQLite en memoria por defecto (INVOICES_DATABASE_URL sin definir)
    Base.metadata.create_all(engine)
    with TestClient(app) as test_client:
        yield test_client
    Base.metadata.drop_all(engine)
