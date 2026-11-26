from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel


class StatementEntryResponse(BaseModel):
    entry_id: uuid.UUID
    transaction_id: uuid.UUID
    type: str
    direction: str
    amount_cents: int
    balance_after_cents: int
    description: str | None
    created_at: datetime


class StatementPageResponse(BaseModel):
    items: list[StatementEntryResponse]
    next_cursor: str | None
    has_more: bool
