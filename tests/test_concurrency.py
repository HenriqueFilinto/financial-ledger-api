from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ledger_api.config import Settings
from ledger_api.main import create_app
from ledger_api.models import Account, Transaction


@pytest.fixture()
def _require_postgres(db_engine: Engine) -> None:
    if db_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL row-locking concurrency tests require DATABASE_URL=postgresql+...")


def test_concurrent_withdrawals_prevent_overdraft(
    _require_postgres: None,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice_conc@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Conc"}, headers=alice).json()["id"]
    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "conc-seed"},
    )

    app = create_app(session_factory=session_factory, settings=test_settings)
    barrier = threading.Barrier(10)

    def _withdraw(idx: int) -> int:
        with TestClient(app) as thread_client:
            barrier.wait()
            resp = thread_client.post(
                "/api/v1/transactions/withdraw",
                json={"account_id": acc_id, "amount_cents": 2000},
                headers={**alice, "Idempotency-Key": f"conc-wd-{idx}"},
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(_withdraw, range(10)))

    assert statuses.count(201) == 2
    assert statuses.count(422) == 8
    assert client.get(f"/api/v1/accounts/{acc_id}", headers=alice).json()["balance_cents"] == 1000

    with session_factory() as session:
        global_sum = session.scalar(select(func.coalesce(func.sum(Account.balance_cents), 0)))
        assert global_sum == 0


def test_concurrent_opposing_transfers_no_deadlock(
    _require_postgres: None,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice_opp@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob_opp@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "A1"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "B1"}, headers=bob).json()["id"]

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 10000},
        headers={**alice, "Idempotency-Key": "opp-seed-a"},
    )
    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": b1, "amount_cents": 10000},
        headers={**bob, "Idempotency-Key": "opp-seed-b"},
    )

    app = create_app(session_factory=session_factory, settings=test_settings)
    barrier = threading.Barrier(10)

    def _transfer(idx: int) -> int:
        if idx % 2 == 0:
            headers = {**alice, "Idempotency-Key": f"opp-ab-{idx}"}
            payload = {"from_account_id": a1, "to_account_id": b1, "amount_cents": 1000}
        else:
            headers = {**bob, "Idempotency-Key": f"opp-ba-{idx}"}
            payload = {"from_account_id": b1, "to_account_id": a1, "amount_cents": 1000}
        with TestClient(app) as thread_client:
            barrier.wait()
            resp = thread_client.post(
                "/api/v1/transactions/transfer",
                json=payload,
                headers=headers,
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(_transfer, range(10)))

    assert statuses == [201] * 10
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 10000
    assert client.get(f"/api/v1/accounts/{b1}", headers=bob).json()["balance_cents"] == 10000

    with session_factory() as session:
        global_sum = session.scalar(select(func.coalesce(func.sum(Account.balance_cents), 0)))
        assert global_sum == 0


def test_concurrent_identical_idempotency_key_executes_once(
    _require_postgres: None,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice_idem@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Idem"}, headers=alice).json()["id"]

    app = create_app(session_factory=session_factory, settings=test_settings)
    barrier = threading.Barrier(5)

    def _deposit(_idx: int) -> tuple[int, str, str | None]:
        with TestClient(app) as thread_client:
            barrier.wait()
            resp = thread_client.post(
                "/api/v1/transactions/deposit",
                json={"account_id": acc_id, "amount_cents": 3000},
                headers={**alice, "Idempotency-Key": "parallel-same-key"},
            )
            return (
                resp.status_code,
                resp.json()["id"],
                resp.headers.get("Idempotency-Replayed"),
            )

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_deposit, range(5)))

    assert all(code == 201 for code, _, _ in results)
    tx_ids = {tx_id for _, tx_id, _ in results}
    assert len(tx_ids) == 1
    replayed_flags = [flag for _, _, flag in results]
    assert replayed_flags.count("true") == 4
    assert replayed_flags.count(None) == 1

    assert client.get(f"/api/v1/accounts/{acc_id}", headers=alice).json()["balance_cents"] == 3000
    with session_factory() as session:
        tx_count = session.scalar(select(func.count(Transaction.id)))
        assert tx_count == 1


def test_concurrent_duplicate_reversals_return_one_201_and_rest_409(
    _require_postgres: None,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice_rev@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob_rev@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "A1"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "B1"}, headers=bob).json()["id"]

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "rev-conc-dep"},
    )
    tx_id = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 4000},
        headers={**alice, "Idempotency-Key": "rev-conc-tr"},
    ).json()["id"]

    app = create_app(session_factory=session_factory, settings=test_settings)
    barrier = threading.Barrier(5)

    def _reverse(idx: int) -> tuple[int, str | None]:
        with TestClient(app) as thread_client:
            barrier.wait()
            resp = thread_client.post(
                f"/api/v1/transactions/{tx_id}/reverse",
                json={"description": f"Parallel reverse {idx}"},
                headers={**alice, "Idempotency-Key": f"rev-conc-{idx}"},
            )
            code = resp.json().get("error", {}).get("code") if resp.status_code != 201 else None
            return resp.status_code, code

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_reverse, range(5)))

    statuses = [status for status, _ in results]
    assert statuses.count(201) == 1
    assert statuses.count(409) == 4
    assert all(code == "ALREADY_REVERSED" for status, code in results if status == 409)
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 5000
    assert client.get(f"/api/v1/accounts/{b1}", headers=bob).json()["balance_cents"] == 0
