from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize("bad_key", [None, "", "   ", "k" * 129])
def test_missing_blank_and_oversized_idempotency_key_returns_400(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    bad_key: str | None,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    a1 = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    headers = dict(alice)
    if bad_key is not None:
        headers["Idempotency-Key"] = bad_key

    resp = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 1000},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"


def test_identical_retry_replays_response_without_double_charging(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    a1 = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    payload = {"account_id": a1, "amount_cents": 2500, "description": "Salary"}
    headers = {**alice, "Idempotency-Key": "retry-key-1"}

    first = client.post("/api/v1/transactions/deposit", json=payload, headers=headers)
    assert first.status_code == 201
    assert "Idempotency-Replayed" not in first.headers

    second = client.post("/api/v1/transactions/deposit", json=payload, headers=headers)
    assert second.status_code == 201
    assert second.headers.get("Idempotency-Replayed") == "true"
    assert second.json() == first.json()

    balance = client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"]
    assert balance == 2500


def test_same_key_different_payload_or_endpoint_returns_409(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    a1 = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    first = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "conflict-key"},
    )
    assert first.status_code == 201

    diff_amount = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 6000},
        headers={**alice, "Idempotency-Key": "conflict-key"},
    )
    assert diff_amount.status_code == 409
    assert diff_amount.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    diff_endpoint = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": a1, "amount_cents": 5000},
        headers={**alice, "Idempotency-Key": "conflict-key"},
    )
    assert diff_endpoint.status_code == 409
    assert diff_endpoint.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"


def test_same_key_different_users_succeeds_independently(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    a1 = client.post("/api/v1/accounts", json={"name": "Alice"}, headers=alice).json()["id"]
    b1 = client.post("/api/v1/accounts", json={"name": "Bob"}, headers=bob).json()["id"]

    r1 = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "shared-key"},
    )
    r2 = client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": b1, "amount_cents": 2000},
        headers={**bob, "Idempotency-Key": "shared-key"},
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["id"] != r2.json()["id"]
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 1000
    assert client.get(f"/api/v1/accounts/{b1}", headers=bob).json()["balance_cents"] == 2000


def test_failed_422_attempt_does_not_lock_idempotency_key(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    a1 = client.post("/api/v1/accounts", json={"name": "Main"}, headers=alice).json()["id"]

    failed = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": a1, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "reusable-after-422"},
    )
    assert failed.status_code == 422

    client.post(
        "/api/v1/transactions/deposit",
        json={"account_id": a1, "amount_cents": 1500},
        headers={**alice, "Idempotency-Key": "fund-first"},
    )

    succeeded = client.post(
        "/api/v1/transactions/withdraw",
        json={"account_id": a1, "amount_cents": 1000},
        headers={**alice, "Idempotency-Key": "reusable-after-422"},
    )
    assert succeeded.status_code == 201
    assert "Idempotency-Replayed" not in succeeded.headers
    assert client.get(f"/api/v1/accounts/{a1}", headers=alice).json()["balance_cents"] == 500
