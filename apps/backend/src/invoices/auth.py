"""Autorización por endpoint con tokens bearer estáticos por rol (design D7,
corpus/02-security-baseline.md §4).

Falla cerrada: un rol sin token configurado no se puede obtener. `issuer` implica `reader`.
"""

import hmac
from enum import StrEnum

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from invoices.config import Settings, get_settings


class Role(StrEnum):
    READER = "reader"
    ISSUER = "issuer"


_bearer = HTTPBearer(auto_error=False)
_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Se necesita un token válido",
    headers={"WWW-Authenticate": "Bearer"},
)


def _granted_role(token: str, settings: Settings) -> Role | None:
    presented = token.encode()
    granted: Role | None = None
    # Se comparan los dos tokens siempre, en tiempo constante.
    candidates = ((Role.ISSUER, settings.issuer_token), (Role.READER, settings.reader_token))
    for role, secret in candidates:
        expected = secret.get_secret_value() if secret is not None else ""
        if expected and hmac.compare_digest(presented, expected.encode()) and granted is None:
            granted = role
    return granted


class RoleGuard:
    """Dependencia de FastAPI que exige un rol. Cada ruta de `/api/invoices` declara la suya."""

    def __init__(self, role: Role) -> None:
        self.role = role

    def __call__(
        self,
        credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
        settings: Settings = Depends(get_settings),
    ) -> Role:
        if credentials is None:
            raise _UNAUTHORIZED
        granted = _granted_role(credentials.credentials, settings)
        if granted is None:
            raise _UNAUTHORIZED
        if self.role is Role.ISSUER and granted is not Role.ISSUER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Se necesita el rol issuer"
            )
        return granted


def require_role(role: Role) -> RoleGuard:
    return RoleGuard(role)
