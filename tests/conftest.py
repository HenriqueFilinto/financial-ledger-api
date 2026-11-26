from __future__ import annotations

import os
from collections.abc import Callable, Iterator

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ledger_api.config import Settings
from ledger_api.db import create_db_engine, create_session_factory
from ledger_api.main import create_app
from ledger_api.models import (
    SYSTEM_ACCOUNT_NUMBER,
    Account,
    IdempotencyKey,
    LedgerEntry,
    Transaction,
    User,
)
from ledger_api.seed import ensure_system_account


@pytest.fixture(scope="session")
def test_settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        db_file = tmp_path_factory.mktemp("db") / "test_ledger.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
    return Settings(
        database_url=db_url,
        secret_key=os.getenv("SECRET_KEY", "test-secret-key-at-least-32-bytes-long"),
        access_token_expire_minutes=60,
    )


@pytest.fixture(scope="session")
def db_engine(test_settings: Settings) -> Iterator[Engine]:
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", test_settings.database_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_settings.database_url, pool_size=20)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


@pytest.fixture(autouse=True)
def _clean_database(session_factory: sessionmaker[Session]) -> Iterator[None]:
    with session_factory() as session:
        session.execute(delete(LedgerEntry))
        session.execute(delete(Transaction).where(Transaction.reversed_transaction_id.is_not(None)))
        session.execute(delete(Transaction))
        session.execute(delete(IdempotencyKey))
        session.execute(delete(Account).where(Account.account_number != SYSTEM_ACCOUNT_NUMBER))
        session.execute(delete(User))
        session.execute(
            update(Account)
            .where(Account.account_number == SYSTEM_ACCOUNT_NUMBER)
            .values(balance_cents=0, is_active=True)
        )
        session.commit()
        ensure_system_account(session)
    yield


@pytest.fixture()
def db_session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


@pytest.fixture()
def client(
    session_factory: sessionmaker[Session],
    test_settings: Settings,
) -> Iterator[TestClient]:
    app = create_app(session_factory=session_factory, settings=test_settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_headers_factory(
    client: TestClient,
) -> Callable[[str, str, str], dict[str, str]]:
    def _create(
        email: str = "user@example.com",
        password: str = "StrongPassword123!",
        full_name: str = "Test User",
    ) -> dict[str, str]:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "full_name": full_name, "password": password},
        )
        assert reg.status_code == 201, reg.text
        login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return _create
