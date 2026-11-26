from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

MAX_CENTS = (2**63) - 1
PositiveCents = Annotated[StrictInt, Field(gt=0, le=MAX_CENTS)]


def _normalize_description(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class DepositRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: uuid.UUID
    amount_cents: PositiveCents
    description: str | None = Field(default=None, max_length=255)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return _normalize_description(value)


class WithdrawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: uuid.UUID
    amount_cents: PositiveCents
    description: str | None = Field(default=None, max_length=255)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return _normalize_description(value)


class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_account_id: uuid.UUID
    to_account_id: uuid.UUID
    amount_cents: PositiveCents
    description: str | None = Field(default=None, max_length=255)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return _normalize_description(value)


class ReverseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=255)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return _normalize_description(value)


class LedgerEntryResponse(BaseModel):
    """Public ledger entry view; intentionally omits balance_after_cents to prevent leaks."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    direction: str
    amount_cents: int
    created_at: datetime


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    amount_cents: int
    currency: str
    description: str | None
    initiated_by_user_id: uuid.UUID
    reversed_transaction_id: uuid.UUID | None
    created_at: datetime
    entries: list[LedgerEntryResponse]
