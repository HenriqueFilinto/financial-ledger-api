from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ledger_api.models import SYSTEM_ACCOUNT_ID, Account, LedgerEntry, Transaction


def _assert_double_entry_invariants(db_session: Session) -> None:
    db_session.expire_all()

    # 1. Every transaction has exactly 2 ledger entries summing to 0
    tx_rows = db_session.execute(
        select(
            LedgerEntry.transaction_id,
            func.count(LedgerEntry.id),
            func.sum(LedgerEntry.amount_cents),
        ).group_by(LedgerEntry.transaction_id)
    ).all()
    tx_count = db_session.scalar(select(func.count(Transaction.id)))
    assert len(tx_rows) == tx_count
    for _tx_id, entry_count, entry_sum in tx_rows:
        assert entry_count == 2
        assert entry_sum == 0

    # 2. Every account balance equals SUM(ledger_entries.amount_cents)
    accounts = db_session.scalars(select(Account)).all()
    for acc in accounts:
        ledger_sum = (
            db_session.scalar(
                select(func.coalesce(func.sum(LedgerEntry.amount_cents), 0)).where(
                    LedgerEntry.account_id == acc.id
                )
            )
            or 0
        )
        assert acc.balance_cents == ledger_sum

    # 3. Global sum of all account balances (users + system) is strictly 0
    global_sum = db_session.scalar(select(func.coalesce(func.sum(Account.balance_cents), 0)))
    assert global_sum == 0


def test_deposit_withdraw_transfer_and_double_entry_invariants(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    db_session: Session,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "Alice 1"}, headers=alice).json()["id"]
    a2 = client.post("/api/v1/accounts", json={"name": "Alice 2"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "Bob 1"}, headers=bob).json()["id"]

    # Deposit 10000 cents into A1
    dep = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 10000, "description": "Initial funding"},
        headers={**alice, "Idempotency-Key": "dep-1"},
    )
    assert dep.status_code == 201
    dep_data = dep.json()
    assert dep_data["type"] == "deposit"
    assert dep_data["amount_cents"] == 10000
    assert dep_data["reversed_transaction_id"] is None
    assert len(dep_data["entries"]) == 2
    assert sum(e["amount_cents"] for e in dep_data["entries"]) == 0
    # Privacy rule: balance_after_cents must never appear in TransactionResponse
    for entry in dep_data["entries"]:
        assert "balance_after_cents" not in entry

    # Withdraw 2500 cents from A1
    wd = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": a1, "amount_cents": 2500, "description": "ATM"},
        headers={**alice, "Idempotency-Key": "wd-1"},
    )
    assert wd.status_code == 201
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 7500

    # P2P transfer 3000 cents from A1 to B1
    p2p = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 3000},
        headers={**alice, "Idempotency-Key": "tr-1"},
    )
    assert p2p.status_code == 201
    for entry in p2p.json()["entries"]:
        assert "balance_after_cents" not in entry
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 4500
    assert client.get(f"/api/v1/accounts/{b1}", headers=bob).json()["balance_cents"] == 3000

    # Self-transfer 1000 cents from A1 to A2
    self_tr = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": a2, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "tr-2"},
    )
    assert self_tr.status_code == 201
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 3500
    assert client.get(f"/api/v1/accounts/{a2}", headers=alice).json()["balance_cents"] == 1000

    _assert_double_entry_invariants(db_session)


@pytest.mark.parametrize("bad_amount", [0, -100, 100.5, 100.0, "100", True, False])
def test_amount_cents_strict_int_validation(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    bad_amount: object,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    a1 = client.post("/api/v1/accounts", json={"name": "Alice 1"}, headers=alice).json()["id"]

    resp = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": bad_amount},
        headers={**alice, "Idempotency-Key": f"bad-{bad_amount}"},
    )
    assert resp.status_code == 422


def test_business_rule_rejections_and_transaction_visibility(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")
    carol = auth_headers_factory("carol@example.com", "StrongPassword123!", "Carol")

    a1 = client.post("/api/v1/accounts", json={"name": "Alice 1"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "Bob 1"}, headers=bob).json()["id"]
    a_inactive = client.post(
        "/api/v1/accounts", json={"name": "Alice Closed"}, headers=alice
    ).json()["id"]
    client.post(f"/api/v1/accounts/{a_inactive}/deactivate", headers=alice)

    # Seed 5000 into A1
    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "seed-1"},
    )

    # Withdraw > balance -> 422
    wd_over = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": a1, "amount_cents": 5001},
        headers={**alice, "Idempotency-Key": "wd-over"},
    )
    assert wd_over.status_code == 422
    assert wd_over.json()["error"]["code"] == "INSUFFICIENT_FUNDS"

    # Transfer > balance -> 422
    tr_over = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 5001},
        headers={**alice, "Idempotency-Key": "tr-over"},
    )
    assert tr_over.status_code == 422
    assert tr_over.json()["error"]["code"] == "INSUFFICIENT_FUNDS"

    # Same-account transfer -> 422
    same_acc = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": a1, "amount_cents": 100},
        headers={**alice, "Idempotency-Key": "tr-same"},
    )
    assert same_acc.status_code == 422
    assert same_acc.json()["error"]["code"] == "SAME_ACCOUNT_TRANSFER"

    # Transfer targeting SYS-EXTERNAL-BRL -> 422
    sys_dest = client.post(
        "/api/v1/transactions/transfer",
        json={
            "from_account_id": a1,
            "to_account_id": str(SYSTEM_ACCOUNT_ID),
            "amount_cents": 100,
        },
        headers={**alice, "Idempotency-Key": "tr-sys"},
    )
    assert sys_dest.status_code == 422
    assert sys_dest.json()["error"]["code"] == "INVALID_DESTINATION_ACCOUNT"

    # Transfer to nonexistent account -> 404
    missing_dest = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": str(uuid.uuid4()), "amount_cents": 100},
        headers={**alice, "Idempotency-Key": "tr-missing"},
    )
    assert missing_dest.status_code == 404

    # Deposit/withdraw/transfer on another user's account -> 403
    forbid_dep = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 100},
        headers={**bob, "Idempotency-Key": "bob-hack-dep"},
    )
    assert forbid_dep.status_code == 403

    # Inactive account rejections -> 422
    inactive_dep = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a_inactive, "amount_cents": 100},
        headers={**alice, "Idempotency-Key": "inact-dep"},
    )
    assert inactive_dep.status_code == 422
    assert inactive_dep.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    inactive_tr = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": a_inactive, "amount_cents": 100},
        headers={**alice, "Idempotency-Key": "inact-tr"},
    )
    assert inactive_tr.status_code == 422
    assert inactive_tr.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    # Successful P2P transfer visibility
    tr_ok = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "tr-ok"},
    )
    assert tr_ok.status_code == 201
    tx_id = tr_ok.json()["id"]

    # Initiator and recipient can view; unrelated Carol gets 403; nonexistent gets 404
    assert client.get(f"/api/v1/transactions/{tx_id}", headers=alice).status_code == 200
    bob_view = client.get(f"/api/v1/transactions/{tx_id}", headers=bob)
    assert bob_view.status_code == 200
    for entry in bob_view.json()["entries"]:
        assert "balance_after_cents" not in entry
    assert client.get(f"/api/v1/transactions/{tx_id}", headers=carol).status_code == 403
    assert client.get(f"/api/v1/transactions/{uuid.uuid4()}", headers=alice).status_code == 404


def test_reversal_rules_and_invariants(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    db_session: Session,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "Alice 1"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "Bob 1"}, headers=bob).json()["id"]

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 10000},
        headers={**alice, "Idempotency-Key": "dep-1"},
    )
    tr1 = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 4000},
        headers={**alice, "Idempotency-Key": "tr-1"},
    ).json()

    # Recipient Bob is NOT initiator -> 403
    bob_rev = client.post(
        f"/api/v1/transactions/{tr1['id']}/reverse",
        json={"description": "Unauthorized reversal"},
        headers={**bob, "Idempotency-Key": "bob-rev"},
    )
    assert bob_rev.status_code == 403
    assert bob_rev.json()["error"]["code"] == "TRANSACTION_FORBIDDEN"

    # If Bob withdraws 3500, Bob only has 500 left -> reversal of 4000 fails 422 INSUFFICIENT_FUNDS
    client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": b1, "amount_cents": 3500},
        headers={**bob, "Idempotency-Key": "bob-wd"},
    )
    rev_insufficient = client.post(
        f"/api/v1/transactions/{tr1['id']}/reverse",
        json={"description": "Try reverse"},
        headers={**alice, "Idempotency-Key": "rev-fail-funds"},
    )
    assert rev_insufficient.status_code == 422
    assert rev_insufficient.json()["error"]["code"] == "INSUFFICIENT_FUNDS"

    # Bob re-deposits 3500 so Bob has 4000 again -> reversal succeeds
    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": b1, "amount_cents": 3500},
        headers={**bob, "Idempotency-Key": "bob-redep"},
    )
    rev_ok = client.post(
        f"/api/v1/transactions/{tr1['id']}/reverse",
        json={"description": "Refund"},
        headers={**alice, "Idempotency-Key": "rev-ok"},
    )
    assert rev_ok.status_code == 201
    rev_data = rev_ok.json()
    assert rev_data["type"] == "reversal"
    assert rev_data["reversed_transaction_id"] == tr1["id"]
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 10000
    assert client.get(f"/api/v1/accounts/{b1}", headers=bob).json()["balance_cents"] == 0

    # Double reversal -> 409 ALREADY_REVERSED
    rev_dup = client.post(
        f"/api/v1/transactions/{tr1['id']}/reverse",
        json={"description": "Second try"},
        headers={**alice, "Idempotency-Key": "rev-dup"},
    )
    assert rev_dup.status_code == 409
    assert rev_dup.json()["error"]["code"] == "ALREADY_REVERSED"

    # Reversing a reversal -> 422 CANNOT_REVERSE_REVERSAL
    rev_of_rev = client.post(
        f"/api/v1/transactions/{rev_data['id']}/reverse",
        json={},
        headers={**alice, "Idempotency-Key": "rev-of-rev"},
    )
    assert rev_of_rev.status_code == 422
    assert rev_of_rev.json()["error"]["code"] == "CANNOT_REVERSE_REVERSAL"

    # Reversal touching an inactive account -> 422 ACCOUNT_INACTIVE
    tr2 = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "tr-2"},
    ).json()
    client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": b1, "amount_cents": 1000},
        headers={**bob, "Idempotency-Key": "bob-empty"},
    )
    client.post(f"/api/v1/accounts/{b1}/deactivate", headers=bob)
    rev_inactive = client.post(
        f"/api/v1/transactions/{tr2['id']}/reverse",
        json={},
        headers={**alice, "Idempotency-Key": "rev-inact"},
    )
    assert rev_inactive.status_code == 422
    assert rev_inactive.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    _assert_double_entry_invariants(db_session)


def test_biginteger_overflow_returns_422_instead_of_500(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice_ovf@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Max"}, headers=alice).json()["id"]

    # Above signed 64-bit integer max -> 422 Pydantic validation
    too_large = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 10**20},
        headers={**alice, "Idempotency-Key": "ovf-1"},
    )
    assert too_large.status_code == 422

    # Cumulative balance overflow -> 422 AMOUNT_OVERFLOW (not 500)
    max_i64 = (2**63) - 1
    first = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": max_i64},
        headers={**alice, "Idempotency-Key": "ovf-2"},
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 1},
        headers={**alice, "Idempotency-Key": "ovf-3"},
    )
    assert second.status_code == 422
    assert second.json()["error"]["code"] == "AMOUNT_OVERFLOW"


def test_reversal_rechecks_already_reversed_after_locking_accounts(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from ledger_api.services import ledger_service

    alice = auth_headers_factory("alice_race@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob_race@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "A1"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "B1"}, headers=bob).json()["id"]

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "race-dep"},
    )
    tr = client.post(
        "/api/v1/transactions/transfer",
        json={"from_account_id": a1, "to_account_id": b1, "amount_cents": 4000},
        headers={**alice, "Idempotency-Key": "race-tr"},
    ).json()

    # Simulate a competing reversal committing right as this request acquires account locks:
    # recipient balance becomes 0 AND a reversal transaction now exists for tr["id"].
    original_lock = ledger_service._lock_accounts_ordered

    def _lock_with_competing_reversal(
        db: Session,
        account_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, Account]:
        locked = original_lock(db, account_ids)
        b_acc = locked[uuid.UUID(b1)]
        b_acc.balance_cents = 0
        db.add(
            Transaction(
                id=uuid.uuid4(),
                type="reversal",
                amount_cents=4000,
                currency="BRL",
                initiated_by_user_id=uuid.UUID(tr["initiated_by_user_id"]),
                reversed_transaction_id=uuid.UUID(tr["id"]),
                created_at=datetime.now(UTC),
            )
        )
        db.flush()
        return locked

    monkeypatch.setattr(ledger_service, "_lock_accounts_ordered", _lock_with_competing_reversal)

    resp = client.post(
        f"/api/v1/transactions/{tr['id']}/reverse",
        json={"description": "Competing reversal"},
        headers={**alice, "Idempotency-Key": "race-rev-2"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "ALREADY_REVERSED"
