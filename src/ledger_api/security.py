from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from jwt import PyJWTError

from ledger_api.config import Settings
from ledger_api.errors import UnauthorizedError

_password_hasher = PasswordHasher()


def _require_secret_key(settings: Settings) -> str:
    if len(settings.secret_key) < 32:
        raise RuntimeError("SECRET_KEY must be configured with at least 32 characters.")
    return settings.secret_key


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: uuid.UUID, settings: Settings) -> tuple[str, int]:
    secret_key = _require_secret_key(settings)
    expires_in = settings.access_token_expire_minutes * 60
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
    }
    token = jwt.encode(payload, secret_key, algorithm=settings.jwt_algorithm)
    return token, expires_in


def decode_access_token(token: str, settings: Settings) -> uuid.UUID:
    secret_key = _require_secret_key(settings)
    try:
        payload = jwt.decode(token, secret_key, algorithms=[settings.jwt_algorithm])
        sub = payload.get("sub")
        if not isinstance(sub, str):
            raise UnauthorizedError("INVALID_TOKEN", "Access token is invalid.")
        return uuid.UUID(sub)
    except (PyJWTError, ValueError) as exc:
        raise UnauthorizedError("INVALID_TOKEN", "Access token is invalid or expired.") from exc
