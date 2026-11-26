from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from ledger_api.models import LedgerEntry, Transaction


def test_statement_orders_newest_first_and_includes_running_balance(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 10000, "description": "Deposit 1"},
        headers={**alice, "Idempotency-Key": "st-1"},
    )
    client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": acc_id, "amount_cents": 2000, "description": "Withdraw 1"},
        headers={**alice, "Idempotency-Key": "st-2"},
    )
    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 500, "description": "Deposit 2"},
        headers={**alice, "Idempotency-Key": "st-3"},
    )

    resp = client.get(f"/api/v1/accounts/{acc_id}/statement", headers=alice)
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_more"] is False
    assert data["next_cursor"] is None
    items = data["items"]
    assert len(items) == 3
    assert [item["balance_after_cents"] for item in items] == [8500, 8000, 10000]
    assert [item["amount_cents"] for item in items] == [500, -2000, 10000]
    assert [item["direction"] for item in items] == ["credit", "debit", "credit"]
    assert [item["type"] for item in items] == ["deposit", "withdraw", "deposit"]


def test_statement_cursor_pagination_stable_under_concurrent_inserts(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    tx_ids = []
    for i in range(1, 6):
        r = client.post(
            "/api/v1/transactions/deposit",
            json={"account_id": acc_id, "amount_cents": i * 100, "description": f"Dep {i}"},
            headers={**alice, "Idempotency-Key": f"pg-{i}"},
        )
        assert r.status_code == 201
        tx_ids.append(r.json()["id"])

    # Page 1: expects newest 2 (Dep 5, Dep 4)
    p1 = client.get(f"/api/v1/accounts/{acc_id}/statement?limit=2", headers=alice).json()
    assert len(p1["items"]) == 2
    assert p1["has_more"] is True
    assert p1["next_cursor"] is not None

    # Insert a brand-new 6th transaction mid-pagination
    r6 = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 600, "description": "Dep 6"},
        headers={**alice, "Idempotency-Key": "pg-6"},
    )
    assert r6.status_code == 201
    tx6_id = r6.json()["id"]

    # Continue paginating using next_cursor
    p2 = client.get(
        f"/api/v1/accounts/{acc_id}/statement?limit=2&cursor={p1['next_cursor']}",
        headers=alice,
    ).json()
    assert len(p2["items"]) == 2
    assert p2["has_more"] is True

    p3 = client.get(
        f"/api/v1/accounts/{acc_id}/statement?limit=2&cursor={p2['next_cursor']}",
        headers=alice,
    ).json()
    assert len(p3["items"]) == 1
    assert p3["has_more"] is False
    assert p3["next_cursor"] is None

    collected = [item["transaction_id"] for page in (p1, p2, p3) for item in page["items"]]
    # Must contain all original 5 transactions exactly once, unaffected by tx6 inserted after page 1
    assert len(collected) == 5
    assert len(set(collected)) == 5
    assert set(collected) == set(tx_ids)
    assert tx6_id not in collected


def test_statement_cursor_tie_breaks_identical_timestamps(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    db_session: Session,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "TieBreak"}, headers=alice).json()["id"]

    for i in range(3):
        r = client.post(
            "/api/v1/transactions/deposit",
            json={"account_id": acc_id, "amount_cents": 100 * (i + 1)},
            headers={**alice, "Idempotency-Key": f"tie-{i}"},
        )
        assert r.status_code == 201

    # Force identical created_at across all 3 entries on this account
    same_ts = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
    db_session.execute(update(LedgerEntry).values(created_at=same_ts))
    db_session.execute(update(Transaction).values(created_at=same_ts))
    db_session.commit()

    seen_entry_ids: list[str] = []
    cursor: str | None = None
    while True:
        url = f"/api/v1/accounts/{acc_id}/statement?limit=1"
        if cursor:
            url += f"&cursor={cursor}"
        page = client.get(url, headers=alice).json()
        assert len(page["items"]) == 1
        seen_entry_ids.append(page["items"][0]["entry_id"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        cursor = page["next_cursor"]

    assert len(seen_entry_ids) == 3
    assert len(set(seen_entry_ids)) == 3
    # Deterministic id DESC order when timestamps tie
    assert seen_entry_ids == sorted(seen_entry_ids, reverse=True)


def test_statement_filters_by_type_and_date_range(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    db_session: Session,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    acc_id = client.post("/api/v1/accounts", json={"name": "Filtered"}, headers=alice).json()["id"]

    t1 = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": acc_id, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "f-1"},
    ).json()["id"]
    t2 = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": acc_id, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "f-2"},
    ).json()["id"]

    # Space timestamps apart deterministically
    old_ts = datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
    new_ts = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    db_session.execute(
        update(LedgerEntry)
        .where(LedgerEntry.transaction_id == uuid.UUID(t1))
        .values(created_at=old_ts)
    )
    db_session.execute(
        update(LedgerEntry)
        .where(LedgerEntry.transaction_id == uuid.UUID(t2))
        .values(created_at=new_ts)
    )
    db_session.commit()

    # Filter by type=withdraw
    only_wd = client.get(f"/api/v1/accounts/{acc_id}/statement?type=withdraw", headers=alice).json()
    assert len(only_wd["items"]) == 1
    assert only_wd["items"][0]["transaction_id"] == t2

    # Filter by date range covering only t1
    ranged = client.get(
        f"/api/v1/accounts/{acc_id}/statement",
        params={
            "date_from": (old_ts - timedelta(hours=1)).isoformat(),
            "date_to": (old_ts + timedelta(hours=1)).isoformat(),
        },
        headers=alice,
    ).json()
    assert len(ranged["items"]) == 1
    assert ranged["items"][0]["transaction_id"] == t1

    # Invalid date range (date_from > date_to) -> 422
    bad_range = client.get(
        f"/api/v1/accounts/{acc_id}/statement",
        params={"date_from": new_ts.isoformat(), "date_to": old_ts.isoformat()},
        headers=alice,
    )
    assert bad_range.status_code == 422
    assert bad_range.json()["error"]["code"] == "INVALID_DATE_RANGE"


def test_statement_validation_and_ownership(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")
    acc_id = client.post("/api/v1/accounts", json={"name": "Owned"}, headers=alice).json()["id"]

    # Invalid cursor -> 400
    bad_cursor = client.get(
        f"/api/v1/accounts/{acc_id}/statement?cursor=not-a-valid-cursor",
        headers=alice,
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"

    # Limit bounds -> 422
    assert (
        client.get(f"/api/v1/accounts/{acc_id}/statement?limit=0", headers=alice).status_code == 422
    )
    assert (
        client.get(f"/api/v1/accounts/{acc_id}/statement?limit=101", headers=alice).status_code
        == 422
    )

    # Ownership isolation -> 403 / 404
    assert client.get(f"/api/v1/accounts/{acc_id}/statement", headers=bob).status_code == 403
    assert (
        client.get(f"/api/v1/accounts/{uuid.uuid4()}/statement", headers=alice).status_code == 404
    )
