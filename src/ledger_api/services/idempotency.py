from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledger_api.errors import ConflictError
from ledger_api.models import IdempotencyKey
from ledger_api.schemas.transaction import TransactionResponse


@dataclass(frozen=True)
class IdempotentResult:
    status_code: int
    body: dict[str, Any]
    replayed: bool


def compute_request_hash(endpoint: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"endpoint": endpoint, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def execute_idempotent(
    db: Session,
    *,
    user_id: uuid.UUID,
    key: str,
    endpoint: str,
    payload_dict: dict[str, Any],
    operation: Callable[[Session], TransactionResponse],
) -> IdempotentResult:
    """Single-transaction block-and-replay idempotency executor."""
    request_hash = compute_request_hash(endpoint, payload_dict)

    # Start from a clean transaction snapshot (ends any read-only autobegin from auth dependency).
    if db.in_transaction():
        db.rollback()

    idem_row = IdempotencyKey(
        id=uuid.uuid4(),
        user_id=user_id,
        key=key,
        endpoint=endpoint,
        request_hash=request_hash,
        response_status_code=201,
        response_body="",
        created_at=datetime.now(UTC),
    )

    try:
        with db.begin_nested():
            db.add(idem_row)
            db.flush()
    except IntegrityError as exc:
        db.rollback()
        existing = db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.key == key,
            )
        )
        if existing is None:
            raise ConflictError(
                "IDEMPOTENCY_CONFLICT",
                "Concurrent idempotency conflict; please retry the request.",
            ) from exc
        if existing.request_hash != request_hash:
            raise ConflictError(
                "IDEMPOTENCY_KEY_CONFLICT",
                "Idempotency-Key was already used with a different payload or endpoint.",
            ) from exc
        return IdempotentResult(
            status_code=existing.response_status_code,
            body=json.loads(existing.response_body),
            replayed=True,
        )

    try:
        tx_response = operation(db)
        body = tx_response.model_dump(mode="json")
        idem_row.response_status_code = 201
        idem_row.response_body = json.dumps(body)
        db.commit()
        return IdempotentResult(status_code=201, body=body, replayed=False)
    except Exception:
        db.rollback()
        raise
