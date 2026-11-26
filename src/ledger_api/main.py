from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ledger_api.api.routers.accounts import router as accounts_router
from ledger_api.api.routers.auth import router as auth_router
from ledger_api.api.routers.transactions import router as transactions_router
from ledger_api.config import Settings, get_settings
from ledger_api.db import create_db_engine, create_session_factory
from ledger_api.errors import register_exception_handlers


def create_app(
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    if session_factory is None:
        engine = create_db_engine(resolved_settings.database_url)
        resolved_factory = create_session_factory(engine)
    else:
        resolved_factory = session_factory

    app = FastAPI(
        title="Financial Double-Entry Ledger API",
        version="0.1.0",
    )
    app.state.settings = resolved_settings
    app.state.session_factory = resolved_factory
    register_exception_handlers(app)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(accounts_router, prefix="/api/v1")
    app.include_router(transactions_router, prefix="/api/v1")

    @app.get("/health", tags=["health"])
    def health() -> JSONResponse:
        try:
            with app.state.session_factory() as db:
                db.execute(text("SELECT 1"))
            return JSONResponse(status_code=200, content={"status": "ok", "database": "ok"})
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503,
                content={"status": "error", "database": "unavailable"},
            )

    return app


app = create_app()
