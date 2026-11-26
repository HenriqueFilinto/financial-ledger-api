from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient

from ledger_api.config import Settings


def test_register_normalizes_email_and_returns_201(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "  Alice@Example.COM  ",
            "full_name": "  Alice Silva  ",
            "password": "StrongPassword123!",
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "alice@example.com"
    assert data["full_name"] == "Alice Silva"
    assert "id" in data
    assert "created_at" in data
    assert "password" not in data
    assert "password_hash" not in data


def test_register_duplicate_email_case_insensitive_returns_409(client: TestClient) -> None:
    first = client.post(
        "/api/v1/auth/register",
        json={
            "email": "alice@example.com",
            "full_name": "Alice",
            "password": "StrongPassword123!",
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/auth/register",
        json={
            "email": "  ALICE@Example.COM ",
            "full_name": "Alice Clone",
            "password": "AnotherPassword123!",
        },
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_register_rejects_short_password_and_extra_fields(client: TestClient) -> None:
    short_pw = client.post(
        "/api/v1/auth/register",
        json={
            "email": "bob@example.com",
            "full_name": "Bob",
            "password": "1234567",
        },
    )
    assert short_pw.status_code == 422

    extra_field = client.post(
        "/api/v1/auth/register",
        json={
            "email": "bob@example.com",
            "full_name": "Bob",
            "password": "StrongPassword123!",
            "is_admin": True,
        },
    )
    assert extra_field.status_code == 422


def test_login_succeeds_with_mixed_case_email_and_me_returns_user(client: TestClient) -> None:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "carol@example.com",
            "full_name": "Carol Souza",
            "password": "StrongPassword123!",
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["id"]

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "  CAROL@Example.COM ",
            "password": "StrongPassword123!",
        },
    )
    assert login.status_code == 200
    token_data = login.json()
    assert token_data["token_type"] == "bearer"
    assert token_data["expires_in"] == 3600
    assert isinstance(token_data["access_token"], str) and len(token_data["access_token"]) > 20

    me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token_data['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["id"] == user_id
    assert me.json()["email"] == "carol@example.com"
    assert me.json()["full_name"] == "Carol Souza"


def test_login_rejects_invalid_credentials(client: TestClient) -> None:
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "dave@example.com",
            "full_name": "Dave",
            "password": "StrongPassword123!",
        },
    )

    wrong_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "dave@example.com", "password": "WrongPassword!"},
    )
    assert wrong_pw.status_code == 401
    assert wrong_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "StrongPassword123!"},
    )
    assert unknown_email.status_code == 401
    assert unknown_email.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_me_rejects_missing_invalid_and_expired_jwt(
    client: TestClient,
    test_settings: Settings,
) -> None:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "eve@example.com",
            "full_name": "Eve",
            "password": "StrongPassword123!",
        },
    )
    user_id = reg.json()["id"]

    # Missing header
    assert client.get("/api/v1/auth/me").status_code == 401

    # Malformed token
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code
        == 401
    )

    # Signed with wrong secret
    wrong_secret_token = jwt.encode(
        {
            "sub": user_id,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=30),
        },
        "completely-different-secret-key-at-least-32-bytes",
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {wrong_secret_token}"},
        ).status_code
        == 401
    )

    # Expired token
    expired_token = jwt.encode(
        {
            "sub": user_id,
            "iat": datetime.now(UTC) - timedelta(hours=2),
            "exp": datetime.now(UTC) - timedelta(minutes=1),
        },
        test_settings.secret_key,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        ).status_code
        == 401
    )
