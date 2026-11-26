from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from ledger_api.models import SYSTEM_ACCOUNT_ID, Account


def test_create_and_list_multiple_accounts_per_user(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    acc1 = client.post("/api/v1/accounts", json={"name": "Main Checking"}, headers=alice)
    assert acc1.status_code == 201
    a1 = acc1.json()
    assert a1["name"] == "Main Checking"
    assert a1["currency"] == "BRL"
    assert a1["balance_cents"] == 0
    assert a1["is_active"] is True
    assert a1["account_number"].startswith("ACC-")

    acc2 = client.post("/api/v1/accounts", json={"name": "Savings"}, headers=alice)
    assert acc2.status_code == 201
    a2 = acc2.json()
    assert a2["account_number"] != a1["account_number"]

    bob_acc = client.post("/api/v1/accounts", json={"name": "Bob Account"}, headers=bob)
    assert bob_acc.status_code == 201

    alice_list = client.get("/api/v1/accounts", headers=alice)
    assert alice_list.status_code == 200
    ids = {item["id"] for item in alice_list.json()}
    assert ids == {a1["id"], a2["id"]}
    assert str(SYSTEM_ACCOUNT_ID) not in ids


def test_create_account_rejects_non_brl_and_extra_fields(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bad_currency = client.post(
        "/api/v1/accounts",
        json={"name": "USD", "currency": "USD"},
        headers=alice,
    )
    assert bad_currency.status_code == 422

    extra_field = client.post(
        "/api/v1/accounts",
        json={"name": "Hacked", "balance_cents": 999999},
        headers=alice,
    )
    assert extra_field.status_code == 422


def test_account_ownership_isolation(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    alice_acc = client.post("/api/v1/accounts", json={"name": "Alice Main"}, headers=alice).json()

    own = client.get(f"/api/v1/accounts/{alice_acc['id']}", headers=alice)
    assert own.status_code == 200
    assert own.json()["id"] == alice_acc["id"]

    other = client.get(f"/api/v1/accounts/{alice_acc['id']}", headers=bob)
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "ACCOUNT_FORBIDDEN"

    sys_resp = client.get(f"/api/v1/accounts/{SYSTEM_ACCOUNT_ID}", headers=alice)
    assert sys_resp.status_code == 403
    assert sys_resp.json()["error"]["code"] == "ACCOUNT_FORBIDDEN"

    missing = client.get(f"/api/v1/accounts/{uuid.uuid4()}", headers=alice)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ACCOUNT_NOT_FOUND"


def test_deactivate_account_rules(
    client: TestClient,
    auth_headers_factory: Callable[[str, str, str], dict[str, str]],
    db_session: Session,
) -> None:
    alice = auth_headers_factory("alice@example.com", "StrongPassword123!", "Alice")
    bob = auth_headers_factory("bob@example.com", "StrongPassword123!", "Bob")

    acc = client.post("/api/v1/accounts", json={"name": "Disposable"}, headers=alice).json()
    acc_id = acc["id"]

    # Non-owner cannot deactivate
    forbidden = client.post(f"/api/v1/accounts/{acc_id}/deactivate", headers=bob)
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "ACCOUNT_FORBIDDEN"

    # Non-zero balance cannot be deactivated
    db_session.execute(
        update(Account).where(Account.id == uuid.UUID(acc_id)).values(balance_cents=1500)
    )
    db_session.commit()
    non_zero = client.post(f"/api/v1/accounts/{acc_id}/deactivate", headers=alice)
    assert non_zero.status_code == 422
    assert non_zero.json()["error"]["code"] == "NON_ZERO_BALANCE"

    # Zero balance can be deactivated, and repeating deactivation is idempotent
    db_session.execute(
        update(Account).where(Account.id == uuid.UUID(acc_id)).values(balance_cents=0)
    )
    db_session.commit()
    deactivated = client.post(f"/api/v1/accounts/{acc_id}/deactivate", headers=alice)
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    deactivated_again = client.post(f"/api/v1/accounts/{acc_id}/deactivate", headers=alice)
    assert deactivated_again.status_code == 200
    assert deactivated_again.json()["is_active"] is False
