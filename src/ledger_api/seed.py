from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledger_api.models import (
    DEFAULT_CURRENCY,
    SYSTEM_ACCOUNT_ID,
    SYSTEM_ACCOUNT_NUMBER,
    Account,
)


def ensure_system_account(session: Session) -> Account:
    account = session.scalar(
        select(Account).where(Account.account_number == SYSTEM_ACCOUNT_NUMBER)
    )
    if account is not None:
        return account

    account = Account(
        id=SYSTEM_ACCOUNT_ID,
        user_id=None,
        account_number=SYSTEM_ACCOUNT_NUMBER,
        name="External Settlement (BRL)",
        currency=DEFAULT_CURRENCY,
        balance_cents=0,
        is_system=True,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    session.add(account)
    session.commit()
    return account
