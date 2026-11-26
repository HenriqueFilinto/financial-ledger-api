from __future__ import annotations

import base64
import binascii
import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ledger_api.errors import BadRequestError, UnprocessableError
from ledger_api.models import LedgerEntry, Transaction, User
from ledger_api.schemas.statement import StatementEntryResponse, StatementPageResponse
from ledger_api.services.account_service import get_owned_account


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def encode_cursor(created_at: datetime, entry_id: uuid.UUID) -> str:
    payload = {
        "created_at": _to_utc(created_at).isoformat(),
        "id": str(entry_id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Cursor payload must be an object.")
        created_at_raw = data["created_at"]
        entry_id_raw = data["id"]
        if not isinstance(created_at_raw, str) or not isinstance(entry_id_raw, str):
            raise ValueError("Cursor fields must be strings.")
        created_at = _to_utc(datetime.fromisoformat(created_at_raw))
        entry_id = uuid.UUID(entry_id_raw)
        return created_at, entry_id
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, binascii.Error) as exc:
        raise BadRequestError("INVALID_CURSOR", "Pagination cursor is invalid.") from exc


def get_account_statement(
    db: Session,
    user: User,
    account_id: uuid.UUID,
    *,
    limit: int = 20,
    cursor: str | None = None,
    tx_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> StatementPageResponse:
    get_owned_account(db, user, account_id)

    norm_from = _to_utc(date_from) if date_from is not None else None
    norm_to = _to_utc(date_to) if date_to is not None else None
    if norm_from is not None and norm_to is not None and norm_from > norm_to:
        raise UnprocessableError(
            "INVALID_DATE_RANGE",
            "date_from must be earlier than or equal to date_to.",
        )

    stmt = (
        select(LedgerEntry, Transaction)
        .join(Transaction, LedgerEntry.transaction_id == Transaction.id)
        .where(LedgerEntry.account_id == account_id)
    )

    if tx_type is not None:
        stmt = stmt.where(Transaction.type == tx_type)
    if norm_from is not None:
        stmt = stmt.where(LedgerEntry.created_at >= norm_from)
    if norm_to is not None:
        stmt = stmt.where(LedgerEntry.created_at <= norm_to)

    if cursor is not None:
        cursor_dt, cursor_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                LedgerEntry.created_at < cursor_dt,
                and_(LedgerEntry.created_at == cursor_dt, LedgerEntry.id < cursor_id),
            )
        )

    stmt = stmt.order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(limit + 1)
    rows = db.execute(stmt).all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]

    items = [
        StatementEntryResponse(
            entry_id=entry.id,
            transaction_id=tx.id,
            type=tx.type,
            direction=entry.direction,
            amount_cents=entry.amount_cents,
            balance_after_cents=entry.balance_after_cents,
            description=tx.description,
            created_at=entry.created_at,
        )
        for entry, tx in page_rows
    ]

    next_cursor = None
    if has_more and page_rows:
        last_entry = page_rows[-1][0]
        next_cursor = encode_cursor(last_entry.created_at, last_entry.id)

    return StatementPageResponse(items=items, next_cursor=next_cursor, has_more=has_more)
