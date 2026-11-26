from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ledger_api.errors import ConflictError, ForbiddenError, NotFoundError, UnprocessableError
from ledger_api.models import (
    DEFAULT_CURRENCY,
    SYSTEM_ACCOUNT_ID,
    SYSTEM_ACCOUNT_NUMBER,
    Account,
    LedgerEntry,
    Transaction,
    User,
)
from ledger_api.schemas.transaction import (
    MAX_CENTS,
    DepositRequest,
    ReverseRequest,
    TransactionResponse,
    TransferRequest,
    WithdrawRequest,
)


def _get_system_account_id(db: Session) -> uuid.UUID:
    sys_id = db.scalar(select(Account.id).where(Account.account_number == SYSTEM_ACCOUNT_NUMBER))
    if sys_id is None:
        return SYSTEM_ACCOUNT_ID
    return sys_id


def _lock_accounts_ordered(
    db: Session, account_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Account]:
    """Lock accounts in deterministic ascending UUID order to prevent AB-BA deadlocks."""
    unique_ids = sorted(set(account_ids))
    stmt = (
        select(Account)
        .where(Account.id.in_(unique_ids))
        .order_by(Account.id.asc())
        .with_for_update()
    )
    rows = db.scalars(stmt).all()
    return {acc.id: acc for acc in rows}


def _require_owned_active_account(account: Account | None, user_id: uuid.UUID) -> Account:
    if account is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "Account was not found.")
    if account.is_system or account.user_id != user_id:
        raise ForbiddenError("ACCOUNT_FORBIDDEN", "You do not have access to this account.")
    if not account.is_active:
        raise UnprocessableError("ACCOUNT_INACTIVE", "Account is inactive.")
    return account


def _post_double_entry(
    db: Session,
    *,
    tx_type: str,
    amount_cents: int,
    debit_account: Account,
    credit_account: Account,
    initiated_by_user_id: uuid.UUID,
    description: str | None,
    reversed_transaction_id: uuid.UUID | None = None,
) -> TransactionResponse:
    new_debit_balance = debit_account.balance_cents - amount_cents
    new_credit_balance = credit_account.balance_cents + amount_cents
    if new_credit_balance > MAX_CENTS or new_debit_balance < -MAX_CENTS:
        raise UnprocessableError(
            "AMOUNT_OVERFLOW",
            "Operation would exceed the maximum supported 64-bit integer balance.",
        )

    now = datetime.now(UTC)
    debit_account.balance_cents = new_debit_balance
    credit_account.balance_cents = new_credit_balance

    tx = Transaction(
        id=uuid.uuid4(),
        type=tx_type,
        amount_cents=amount_cents,
        currency=DEFAULT_CURRENCY,
        description=description,
        initiated_by_user_id=initiated_by_user_id,
        reversed_transaction_id=reversed_transaction_id,
        created_at=now,
    )
    debit_entry = LedgerEntry(
        id=uuid.uuid4(),
        transaction_id=tx.id,
        account_id=debit_account.id,
        direction="debit",
        amount_cents=-amount_cents,
        balance_after_cents=debit_account.balance_cents,
        created_at=now,
    )
    credit_entry = LedgerEntry(
        id=uuid.uuid4(),
        transaction_id=tx.id,
        account_id=credit_account.id,
        direction="credit",
        amount_cents=amount_cents,
        balance_after_cents=credit_account.balance_cents,
        created_at=now,
    )
    tx.entries = [credit_entry, debit_entry]

    try:
        with db.begin_nested():
            db.add(tx)
            db.flush()
    except IntegrityError as exc:
        if reversed_transaction_id is not None:
            raise ConflictError(
                "ALREADY_REVERSED",
                "This transaction has already been reversed.",
            ) from exc
        raise

    return TransactionResponse.model_validate(tx)


def deposit(db: Session, user_id: uuid.UUID, payload: DepositRequest) -> TransactionResponse:
    sys_id = _get_system_account_id(db)
    locked = _lock_accounts_ordered(db, [sys_id, payload.account_id])
    target = _require_owned_active_account(locked.get(payload.account_id), user_id)
    sys_account = locked.get(sys_id)
    if sys_account is None:
        raise RuntimeError("System settlement account SYS-EXTERNAL-BRL is missing.")

    return _post_double_entry(
        db,
        tx_type="deposit",
        amount_cents=payload.amount_cents,
        debit_account=sys_account,
        credit_account=target,
        initiated_by_user_id=user_id,
        description=payload.description,
    )


def withdraw(db: Session, user_id: uuid.UUID, payload: WithdrawRequest) -> TransactionResponse:
    sys_id = _get_system_account_id(db)
    locked = _lock_accounts_ordered(db, [sys_id, payload.account_id])
    source = _require_owned_active_account(locked.get(payload.account_id), user_id)
    sys_account = locked.get(sys_id)
    if sys_account is None:
        raise RuntimeError("System settlement account SYS-EXTERNAL-BRL is missing.")

    if source.balance_cents < payload.amount_cents:
        raise UnprocessableError(
            "INSUFFICIENT_FUNDS",
            "Account does not have sufficient balance for this withdrawal.",
        )

    return _post_double_entry(
        db,
        tx_type="withdraw",
        amount_cents=payload.amount_cents,
        debit_account=source,
        credit_account=sys_account,
        initiated_by_user_id=user_id,
        description=payload.description,
    )


def transfer(db: Session, user_id: uuid.UUID, payload: TransferRequest) -> TransactionResponse:
    if payload.from_account_id == payload.to_account_id:
        raise UnprocessableError(
            "SAME_ACCOUNT_TRANSFER",
            "Source and destination accounts must be different.",
        )

    locked = _lock_accounts_ordered(db, [payload.from_account_id, payload.to_account_id])
    source = _require_owned_active_account(locked.get(payload.from_account_id), user_id)
    destination = locked.get(payload.to_account_id)
    if destination is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "Destination account was not found.")
    if destination.is_system:
        raise UnprocessableError(
            "INVALID_DESTINATION_ACCOUNT",
            "Transfers cannot target system accounts.",
        )
    if not destination.is_active:
        raise UnprocessableError("ACCOUNT_INACTIVE", "Destination account is inactive.")
    if source.balance_cents < payload.amount_cents:
        raise UnprocessableError(
            "INSUFFICIENT_FUNDS",
            "Source account does not have sufficient balance for this transfer.",
        )

    return _post_double_entry(
        db,
        tx_type="transfer",
        amount_cents=payload.amount_cents,
        debit_account=source,
        credit_account=destination,
        initiated_by_user_id=user_id,
        description=payload.description,
    )


def reverse_transaction(
    db: Session,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
    payload: ReverseRequest,
) -> TransactionResponse:
    orig_tx = db.scalar(
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .where(Transaction.id == transaction_id)
    )
    if orig_tx is None:
        raise NotFoundError("TRANSACTION_NOT_FOUND", "Transaction was not found.")
    if orig_tx.initiated_by_user_id != user_id:
        raise ForbiddenError(
            "TRANSACTION_FORBIDDEN",
            "Only the user who initiated the transaction can reverse it.",
        )
    if orig_tx.type == "reversal":
        raise UnprocessableError(
            "CANNOT_REVERSE_REVERSAL",
            "A reversal transaction cannot be reversed.",
        )

    existing_reversal = db.scalar(
        select(Transaction.id).where(Transaction.reversed_transaction_id == orig_tx.id)
    )
    if existing_reversal is not None:
        raise ConflictError("ALREADY_REVERSED", "This transaction has already been reversed.")

    orig_debit_entry = next((e for e in orig_tx.entries if e.direction == "debit"), None)
    orig_credit_entry = next((e for e in orig_tx.entries if e.direction == "credit"), None)
    if orig_debit_entry is None or orig_credit_entry is None:
        raise RuntimeError(f"Corrupted ledger entries for transaction {orig_tx.id}.")

    locked = _lock_accounts_ordered(db, [orig_debit_entry.account_id, orig_credit_entry.account_id])

    # Re-check after acquiring account row locks so concurrent duplicate reversals
    # deterministically return 409 ALREADY_REVERSED instead of 422 INSUFFICIENT_FUNDS.
    existing_reversal_after_lock = db.scalar(
        select(Transaction.id).where(Transaction.reversed_transaction_id == orig_tx.id)
    )
    if existing_reversal_after_lock is not None:
        raise ConflictError("ALREADY_REVERSED", "This transaction has already been reversed.")

    # Reversal swaps directions: originally credited account is now debited, and vice versa.
    new_debit_account = locked.get(orig_credit_entry.account_id)
    new_credit_account = locked.get(orig_debit_entry.account_id)
    if new_debit_account is None or new_credit_account is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "One of the involved accounts was not found.")
    if not new_debit_account.is_active or not new_credit_account.is_active:
        raise UnprocessableError(
            "ACCOUNT_INACTIVE",
            "Cannot reverse a transaction involving an inactive account.",
        )
    if not new_debit_account.is_system and new_debit_account.balance_cents < orig_tx.amount_cents:
        raise UnprocessableError(
            "INSUFFICIENT_FUNDS",
            "Account being debited by the reversal does not have sufficient balance.",
        )

    return _post_double_entry(
        db,
        tx_type="reversal",
        amount_cents=orig_tx.amount_cents,
        debit_account=new_debit_account,
        credit_account=new_credit_account,
        initiated_by_user_id=user_id,
        description=payload.description,
        reversed_transaction_id=orig_tx.id,
    )


def get_transaction(db: Session, user: User, transaction_id: uuid.UUID) -> TransactionResponse:
    tx = db.scalar(
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .where(Transaction.id == transaction_id)
    )
    if tx is None:
        raise NotFoundError("TRANSACTION_NOT_FOUND", "Transaction was not found.")

    if tx.initiated_by_user_id != user.id:
        involved_ids = [entry.account_id for entry in tx.entries]
        owned = db.scalar(
            select(Account.id).where(
                Account.id.in_(involved_ids),
                Account.user_id == user.id,
                Account.is_system.is_(False),
            )
        )
        if owned is None:
            raise ForbiddenError(
                "TRANSACTION_FORBIDDEN",
                "You do not have access to this transaction.",
            )

    return TransactionResponse.model_validate(tx)
