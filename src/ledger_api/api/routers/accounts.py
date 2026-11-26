from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from ledger_api.api.deps import get_current_user, get_db_session
from ledger_api.models import User
from ledger_api.schemas.account import AccountCreateRequest, AccountResponse
from ledger_api.schemas.statement import StatementPageResponse
from ledger_api.services.account_service import (
    create_account,
    deactivate_account,
    get_owned_account,
    list_user_accounts,
)
from ledger_api.services.statement_service import get_account_statement

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.post("", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
def create_account_endpoint(
    payload: AccountCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> AccountResponse:
    account = create_account(db, current_user, payload)
    return AccountResponse.model_validate(account)


@router.get("", response_model=list[AccountResponse], status_code=status.HTTP_200_OK)
def list_accounts_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> list[AccountResponse]:
    accounts = list_user_accounts(db, current_user)
    return [AccountResponse.model_validate(acc) for acc in accounts]


@router.get("/{account_id}", response_model=AccountResponse, status_code=status.HTTP_200_OK)
def get_account_endpoint(
    account_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> AccountResponse:
    account = get_owned_account(db, current_user, account_id)
    return AccountResponse.model_validate(account)


@router.post(
    "/{account_id}/deactivate",
    response_model=AccountResponse,
    status_code=status.HTTP_200_OK,
)
def deactivate_account_endpoint(
    account_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> AccountResponse:
    account = deactivate_account(db, current_user, account_id)
    return AccountResponse.model_validate(account)


@router.get(
    "/{account_id}/statement",
    response_model=StatementPageResponse,
    status_code=status.HTTP_200_OK,
)
def get_account_statement_endpoint(
    account_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    tx_type: Literal["deposit", "withdraw", "transfer", "reversal"] | None = Query(
        default=None, alias="type"
    ),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> StatementPageResponse:
    return get_account_statement(
        db,
        current_user,
        account_id,
        limit=limit,
        cursor=cursor,
        tx_type=tx_type,
        date_from=date_from,
        date_to=date_to,
    )
