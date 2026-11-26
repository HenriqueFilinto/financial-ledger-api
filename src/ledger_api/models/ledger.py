from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ledger_api.db import Base, UTCDateTime
from ledger_api.models.account import DEFAULT_CURRENCY


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(
            "type IN ('deposit', 'withdraw', 'transfer', 'reversal')",
            name="ck_transactions_type",
        ),
        CheckConstraint("amount_cents > 0", name="ck_transactions_positive_amount"),
        CheckConstraint("currency = 'BRL'", name="ck_transactions_currency_brl"),
        CheckConstraint(
            "(type = 'reversal' AND reversed_transaction_id IS NOT NULL) "
            "OR (type <> 'reversal' AND reversed_transaction_id IS NULL)",
            name="ck_transactions_reversal_ref",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default=DEFAULT_CURRENCY)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    initiated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    reversed_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("transactions.id"), unique=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )

    entries: Mapped[list[LedgerEntry]] = relationship(
        "LedgerEntry",
        back_populates="transaction",
        order_by="LedgerEntry.direction",
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("direction IN ('debit', 'credit')", name="ck_ledger_entries_direction"),
        CheckConstraint(
            "(direction = 'debit' AND amount_cents < 0) "
            "OR (direction = 'credit' AND amount_cents > 0)",
            name="ck_ledger_entries_signed_amount",
        ),
        UniqueConstraint(
            "transaction_id",
            "account_id",
            "direction",
            name="uq_ledger_entries_tx_account_dir",
        ),
        Index(
            "ix_ledger_entries_account_created_id",
            "account_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("transactions.id"), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("accounts.id"), nullable=False
    )
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )

    transaction: Mapped[Transaction] = relationship("Transaction", back_populates="entries")
