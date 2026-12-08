"""Configuración de poc-invoices: secretos como SecretStr y sin credenciales en el repo
(corpus/02-security-baseline.md §2)."""

import re
import secrets
from pathlib import Path

import pytest

from invoices.config import Settings

REPO = Path(__file__).resolve().parents[3]


def test_secrets_are_hidden_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {name: secrets.token_urlsafe(24) for name in ("ISSUER", "READER", "ORDERS_API")}
    monkeypatch.setenv("INVOICES_ISSUER_TOKEN", values["ISSUER"])
    monkeypatch.setenv("INVOICES_READER_TOKEN", values["READER"])
    monkeypatch.setenv("INVOICES_ORDERS_API_TOKEN", values["ORDERS_API"])

    settings = Settings()

    rendered = repr(settings) + str(settings) + settings.model_dump_json()
    for value in values.values():
        assert value not in rendered
    assert settings.issuer_token is not None
    assert settings.issuer_token.get_secret_value() == values["ISSUER"]


def test_defaults_fail_closed_and_are_fictitious() -> None:
    settings = Settings()
    assert settings.issuer_token is None
    assert settings.reader_token is None
    assert settings.orders_api_token is None
    assert settings.orders_api_url is None
    assert settings.batch_max_orders == 1000
    assert "FICTICIO" in settings.issuer_name
    assert settings.issuer_tax_id.startswith("FICT-")
    assert "FICTICIO" in settings.issuer_address


# Asignaciones a nombres de secreto con un literal largo que mezcla letras y dígitos: la forma
# típica de una credencial pegada en el código o en la documentación (los marcadores de ejemplo
# como "secreto-de-ejemplo" no la tienen).
_CREDENTIAL_SHAPE = re.compile(
    r"""(?ix)(token|secret|password|passwd|api[_-]?key)\w*\s*[:=]\s*["']?
        (?=[A-Za-z0-9_\-+/=.]*[0-9])(?=[A-Za-z0-9_\-+/=.]*[A-Za-z])[A-Za-z0-9_\-+/=.]{16,}"""
)
_SCANNED_SUFFIXES = {".py", ".md", ".toml", ".yml", ".yaml", ".ini", ".json", ".env"}
_SKIPPED_PARTS = {".git", ".venv", "node_modules", ".agents", ".claude", ".codex", ".opencode"}


def test_no_credential_shaped_values_in_repo() -> None:
    offenders = []
    for path in REPO.rglob("*"):
        if not path.is_file() or path.suffix not in _SCANNED_SUFFIXES:
            continue
        if _SKIPPED_PARTS.intersection(path.relative_to(REPO).parts):
            continue
        if path.name in {"uv.lock", "package-lock.json", "apm.lock.yaml"}:
            continue
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), start=1):
            match = _CREDENTIAL_SHAPE.search(line)
            if match and "token_urlsafe" not in line and "get_secret_value" not in line:
                offenders.append(f"{path.relative_to(REPO)}:{number}")
    assert offenders == []
