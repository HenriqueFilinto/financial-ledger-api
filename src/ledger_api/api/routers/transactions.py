from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ledger_api.api.deps import get_current_user, get_db_session, require_idempotency_key
from ledger_api.models import User
from ledger_api.schemas.transaction import (
    DepositRequest,
    ReverseRequest,
    TransactionResponse,
    TransferRequest,
    WithdrawRequest,
)
from ledger_api.services.idempotency import IdempotentResult, execute_idempotent
from ledger_api.services.ledger_service import (
    deposit,
    get_transaction,
    reverse_transaction,
    transfer,
    withdraw,
)

router = APIRouter(prefix="/transactions", tags=["transactions"])


def _build_idempotent_response(result: IdempotentResult) -> JSONResponse:
    headers = {"Idempotency-Replayed": "true"} if result.replayed else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


@router.post("/deposit", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
def deposit_endpoint(
    payload: DepositRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> Response:
    result = execute_idempotent(
        db,
        user_id=current_user.id,
        key=idempotency_key,
        endpoint="POST /api/v1/transactions/deposit",
        payload_dict=payload.model_dump(mode="json"),
        operation=lambda session: deposit(session, current_user.id, payload),
    )
    return _build_idempotent_response(result)


@router.post("/withdraw", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
def withdraw_endpoint(
    payload: WithdrawRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> Response:
    result = execute_idempotent(
        db,
        user_id=current_user.id,
        key=idempotency_key,
        endpoint="POST /api/v1/transactions/withdraw",
        payload_dict=payload.model_dump(mode="json"),
        operation=lambda session: withdraw(session, current_user.id, payload),
    )
    return _build_idempotent_response(result)


@router.post("/transfer", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
def transfer_endpoint(
    payload: TransferRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> Response:
    result = execute_idempotent(
        db,
        user_id=current_user.id,
        key=idempotency_key,
        endpoint="POST /api/v1/transactions/transfer",
        payload_dict=payload.model_dump(mode="json"),
        operation=lambda session: transfer(session, current_user.id, payload),
    )
    return _build_idempotent_response(result)


@router.post(
    "/{transaction_id}/reverse",
    response_model=TransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def reverse_endpoint(
    transaction_id: uuid.UUID,
    payload: ReverseRequest | None = None,
    idempotency_key: str = Depends(require_idempotency_key),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> Response:
    resolved_payload = payload or ReverseRequest()
    result = execute_idempotent(
        db,
        user_id=current_user.id,
        key=idempotency_key,
        endpoint=f"POST /api/v1/transactions/{transaction_id}/reverse",
        payload_dict=resolved_payload.model_dump(mode="json"),
        operation=lambda session: reverse_transaction(
            session, current_user.id, transaction_id, resolved_payload
        ),
    )
    return _build_idempotent_response(result)


@router.get(
    "/{transaction_id}",
    response_model=TransactionResponse,
    status_code=status.HTTP_200_OK,
)
def get_transaction_endpoint(
    transaction_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> TransactionResponse:
    return get_transaction(db, current_user, transaction_id)
