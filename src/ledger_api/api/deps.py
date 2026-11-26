from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from ledger_api.config import Settings
from ledger_api.errors import BadRequestError, UnauthorizedError
from ledger_api.models import User
from ledger_api.security import decode_access_token
from ledger_api.services.auth_service import get_user_by_id

_bearer_scheme = HTTPBearer(auto_error=False)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError("MISSING_TOKEN", "Authentication credentials were not provided.")

    user_id = decode_access_token(credentials.credentials, settings)
    user = get_user_by_id(db, user_id)
    if user is None:
        raise UnauthorizedError("INVALID_TOKEN", "Access token user does not exist.")
    return user


def require_idempotency_key(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str:
    if idempotency_key is None:
        raise BadRequestError(
            "INVALID_IDEMPOTENCY_KEY",
            "Idempotency-Key header is required and must be 1 to 128 characters.",
        )
    stripped = idempotency_key.strip()
    if not stripped or len(stripped) > 128:
        raise BadRequestError(
            "INVALID_IDEMPOTENCY_KEY",
            "Idempotency-Key header must be a non-empty string up to 128 characters.",
        )
    return stripped
