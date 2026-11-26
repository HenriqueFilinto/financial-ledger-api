from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledger_api.db import Base, create_db_engine, create_session_factory
from ledger_api.models import (
    SYSTEM_ACCOUNT_NUMBER,
    Account,
    IdempotencyKey,
    LedgerEntry,
    Transaction,
    User,
)


def test_alembic_upgrade_head_creates_schema_and_seeds_system_account(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_check.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(db_url)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {
            "users",
            "accounts",
            "transactions",
            "ledger_entries",
            "idempotency_keys",
        }.issubset(tables)

        session_factory = create_session_factory(engine)
        with session_factory() as session:
            sys_acc = session.scalar(
                select(Account).where(Account.account_number == SYSTEM_ACCOUNT_NUMBER)
            )
            assert sys_acc is not None
            assert sys_acc.is_system is True
            assert sys_acc.user_id is None
            assert sys_acc.currency == "BRL"
            assert sys_acc.balance_cents == 0
            assert sys_acc.is_active is True

        with engine.connect() as conn:
            migration_ctx = MigrationContext.configure(conn, opts={"compare_type": False})
            diffs = compare_metadata(migration_ctx, Base.metadata)
            assert diffs == [], f"Schema drift detected between ORM and Alembic: {diffs}"
    finally:
        engine.dispose()


def _create_user(db_session: Session, email: str = "constraints@example.com") -> User:
    user = User(
        id=uuid.uuid4(),
        email=email,
        full_name="Constraint Tester",
        password_hash="argon2-dummy-hash",
        created_at=datetime.now(UTC),
    )
    db_session.add(user)
    db_session.commit()
    return user


def test_account_constraints_enforce_balance_owner_and_currency(db_session: Session) -> None:
    user = _create_user(db_session)

    # Non-system account with negative balance must fail CHECK
    db_session.add(
        Account(
            id=uuid.uuid4(),
            user_id=user.id,
            account_number="ACC-NEG-001",
            name="Neg Balance",
            currency="BRL",
            balance_cents=-1,
            is_system=False,
            is_active=True,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Non-system account with NULL user_id must fail CHECK
    db_session.add(
        Account(
            id=uuid.uuid4(),
            user_id=None,
            account_number="ACC-NOUSER-001",
            name="Orphan",
            currency="BRL",
            balance_cents=0,
            is_system=False,
            is_active=True,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Non-BRL currency must fail CHECK
    db_session.add(
        Account(
            id=uuid.uuid4(),
            user_id=user.id,
            account_number="ACC-USD-001",
            name="USD Account",
            currency="USD",
            balance_cents=0,
            is_system=False,
            is_active=True,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # System account with negative balance must succeed
    sys_acc = Account(
        id=uuid.uuid4(),
        user_id=None,
        account_number="SYS-TEST-NEG",
        name="System Test",
        currency="BRL",
        balance_cents=-5000,
        is_system=True,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    db_session.add(sys_acc)
    db_session.commit()
    assert sys_acc.balance_cents == -5000


def test_transaction_ledger_and_idempotency_constraints(db_session: Session) -> None:
    user = _create_user(db_session, email="ledger_constraints@example.com")
    account = Account(
        id=uuid.uuid4(),
        user_id=user.id,
        account_number="ACC-TX-001",
        name="Main",
        currency="BRL",
        balance_cents=0,
        is_system=False,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    db_session.add(account)
    db_session.commit()

    # Zero amount transaction must fail CHECK
    db_session.add(
        Transaction(
            id=uuid.uuid4(),
            type="deposit",
            amount_cents=0,
            currency="BRL",
            initiated_by_user_id=user.id,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Reversal without reversed_transaction_id must fail CHECK
    db_session.add(
        Transaction(
            id=uuid.uuid4(),
            type="reversal",
            amount_cents=100,
            currency="BRL",
            initiated_by_user_id=user.id,
            reversed_transaction_id=None,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Valid deposit transaction to anchor further checks
    orig_tx = Transaction(
        id=uuid.uuid4(),
        type="deposit",
        amount_cents=500,
        currency="BRL",
        initiated_by_user_id=user.id,
        created_at=datetime.now(UTC),
    )
    db_session.add(orig_tx)
    db_session.commit()

    # Non-reversal with reversed_transaction_id must fail CHECK
    db_session.add(
        Transaction(
            id=uuid.uuid4(),
            type="deposit",
            amount_cents=500,
            currency="BRL",
            initiated_by_user_id=user.id,
            reversed_transaction_id=orig_tx.id,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Debit entry with positive amount must fail CHECK
    db_session.add(
        LedgerEntry(
            id=uuid.uuid4(),
            transaction_id=orig_tx.id,
            account_id=account.id,
            direction="debit",
            amount_cents=500,
            balance_after_cents=500,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Credit entry with negative amount must fail CHECK
    db_session.add(
        LedgerEntry(
            id=uuid.uuid4(),
            transaction_id=orig_tx.id,
            account_id=account.id,
            direction="credit",
            amount_cents=-500,
            balance_after_cents=-500,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate reversed_transaction_id must fail UNIQUE
    rev1 = Transaction(
        id=uuid.uuid4(),
        type="reversal",
        amount_cents=500,
        currency="BRL",
        initiated_by_user_id=user.id,
        reversed_transaction_id=orig_tx.id,
        created_at=datetime.now(UTC),
    )
    db_session.add(rev1)
    db_session.commit()

    db_session.add(
        Transaction(
            id=uuid.uuid4(),
            type="reversal",
            amount_cents=500,
            currency="BRL",
            initiated_by_user_id=user.id,
            reversed_transaction_id=orig_tx.id,
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate (user_id, key) in idempotency_keys must fail UNIQUE
    db_session.add(
        IdempotencyKey(
            id=uuid.uuid4(),
            user_id=user.id,
            key="idem-1",
            endpoint="POST /api/v1/transactions/deposit",
            request_hash="a" * 64,
            response_status_code=201,
            response_body="{}",
            created_at=datetime.now(UTC),
        )
    )
    db_session.commit()

    db_session.add(
        IdempotencyKey(
            id=uuid.uuid4(),
            user_id=user.id,
            key="idem-1",
            endpoint="POST /api/v1/transactions/deposit",
            request_hash="a" * 64,
            response_status_code=201,
            response_body="{}",
            created_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
