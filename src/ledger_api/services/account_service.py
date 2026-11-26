from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledger_api.errors import ForbiddenError, NotFoundError, UnprocessableError
from ledger_api.models import Account, User
from ledger_api.schemas.account import AccountCreateRequest


def _generate_account_number() -> str:
    return f"ACC-{secrets.token_hex(6).upper()}"


def create_account(db: Session, user: User, payload: AccountCreateRequest) -> Account:
    account = Account(
        id=uuid.uuid4(),
        user_id=user.id,
        account_number=_generate_account_number(),
        name=payload.name,
        currency=payload.currency,
        balance_cents=0,
        is_system=False,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def list_user_accounts(db: Session, user: User) -> list[Account]:
    stmt = (
        select(Account)
        .where(Account.user_id == user.id, Account.is_system.is_(False))
        .order_by(Account.created_at.asc(), Account.id.asc())
    )
    return list(db.scalars(stmt).all())


def get_owned_account(db: Session, user: User, account_id: uuid.UUID) -> Account:
    account = db.get(Account, account_id)
    if account is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "Account was not found.")
    if account.is_system or account.user_id != user.id:
        raise ForbiddenError("ACCOUNT_FORBIDDEN", "You do not have access to this account.")
    return account


def deactivate_account(db: Session, user: User, account_id: uuid.UUID) -> Account:
    stmt = select(Account).where(Account.id == account_id).with_for_update()
    account = db.scalar(stmt)
    if account is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "Account was not found.")
    if account.is_system or account.user_id != user.id:
        raise ForbiddenError("ACCOUNT_FORBIDDEN", "You do not have access to this account.")
    if not account.is_active:
        return account
    if account.balance_cents != 0:
        raise UnprocessableError(
            "NON_ZERO_BALANCE",
            "Account balance must be zero before deactivation.",
        )

    account.is_active = False
    db.commit()
    db.refresh(account)
    return account
