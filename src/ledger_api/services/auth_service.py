from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledger_api.config import Settings
from ledger_api.errors import ConflictError, UnauthorizedError
from ledger_api.models import User
from ledger_api.schemas.auth import LoginRequest, RegisterRequest, TokenResponse
from ledger_api.security import create_access_token, hash_password, verify_password


def register_user(db: Session, payload: RegisterRequest) -> User:
    normalized_email = str(payload.email).strip().lower()
    user = User(
        id=uuid.uuid4(),
        email=normalized_email,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
        created_at=datetime.now(UTC),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            "EMAIL_ALREADY_REGISTERED",
            "An account with this email already exists.",
        ) from exc
    db.refresh(user)
    return user


def authenticate_user(db: Session, payload: LoginRequest, settings: Settings) -> TokenResponse:
    normalized_email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError("INVALID_CREDENTIALS", "Invalid email or password.")

    access_token, expires_in = create_access_token(user.id, settings)
    return TokenResponse(access_token=access_token, expires_in=expires_in)


def get_user_by_id(db: Session, user_id: uuid.UUID) -> User | None:
    return db.get(User, user_id)
