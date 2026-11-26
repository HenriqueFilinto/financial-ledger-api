from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_returns_503_when_database_unavailable() -> None:
    from sqlalchemy.exc import OperationalError

    from ledger_api.config import Settings
    from ledger_api.main import create_app

    class BrokenSession:
        def __enter__(self) -> BrokenSession:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, *args: object, **kwargs: object) -> None:
            raise OperationalError("SELECT 1", {}, Exception("db down"))

    app = create_app(
        session_factory=lambda: BrokenSession(),  # type: ignore[arg-type]
        settings=Settings(
            database_url="sqlite:///:memory:",
            secret_key="test-secret-key-at-least-32-bytes-long",
        ),
    )
    with TestClient(app) as test_client:
        response = test_client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unavailable"}


def test_framework_http_errors_use_unified_error_envelope(client: TestClient) -> None:
    not_found = client.get("/api/v1/does-not-exist")
    assert not_found.status_code == 404
    assert not_found.json() == {
        "error": {"code": "HTTP_404", "message": "Not Found"},
    }

    method_not_allowed = client.delete("/health")
    assert method_not_allowed.status_code == 405
    assert method_not_allowed.json()["error"]["code"] == "HTTP_405"
    assert isinstance(method_not_allowed.json()["error"]["message"], str)
