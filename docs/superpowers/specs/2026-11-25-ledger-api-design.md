# Financial Double-Entry Ledger REST API — Design Specification

**Date:** 2026-11-25  
**Target Directory:** `C:\Users\SHinj\Documents\projetos\ledger-api`  
**Status:** Ready for User Approval (Builder Review Incorporated)

---

## 1. Intent & Why

Build a portfolio-grade financial REST API that demonstrates real backend engineering practices beyond basic CRUD:

- Double-entry immutable accounting (`transactions` + zero-sum `ledger_entries`).
- Exact integer arithmetic in cents (`BigInteger`), never floating-point money.
- Database-enforced integrity (`CHECK`, `UNIQUE`, `FOREIGN KEY`, `NOT NULL`).
- Network-safe `Idempotency-Key` handling for financial mutations.
- Transactional consistency with deadlock-free row locking on PostgreSQL.
- Authentication with JWT + Argon2 password hashing and strict resource ownership.
- Versioned Alembic migrations, strict Pydantic v2 validation, Pytest integration suite, and GitHub Actions CI running against real PostgreSQL.

The project must remain lightweight enough to develop and test locally on an 8 GB RAM machine (using Python `venv` + SQLite), while targeting PostgreSQL as the primary production/CI database and providing a lean Docker setup for evaluators.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Immutable Double-Entry Ledger:** Every financial event records a `transaction` and exactly two balanced `ledger_entries` whose signed amounts sum to `0`. History is never updated or deleted; corrections happen via `reversal` transactions.
2. **ACID Consistency & Concurrency Safety:** Balances are updated atomically with ledger postings. Concurrent withdrawals cannot overdraft an account, and opposing transfers (`A -> B` and `B -> A`) do not deadlock on PostgreSQL.
3. **Strict Idempotency:** Every financial mutation requires an `Idempotency-Key` header scoped per authenticated user, replaying the original response on identical retries and rejecting payload mismatches with `409 Conflict`.
4. **Pagination & Querying:** Cursor-based paginated account statements ordered newest-first, resilient to concurrent inserts, with optional type and date-range filters.
5. **Real PostgreSQL Verification in CI:** GitHub Actions runs linting, `alembic upgrade head`, and the full integration + concurrency test suite against a real `postgres:16-alpine` service.

### Non-Goals
- Multi-currency FX conversion (single currency `BRL` enforced; `currency` column is present for future extensibility).
- Frontend web UI or admin dashboard (FastAPI's `/docs` OpenAPI UI is sufficient).
- External payment rails (PIX, cards, webhooks), email delivery, refresh-token revocation lists, or RBAC admin roles.
- Distributed infrastructure (Redis, Kafka, Celery, microservices).

### Anti-Goals (Failure Conditions)
- Floating-point numbers anywhere in monetary storage, calculations, or API payloads.
- `UPDATE` or `DELETE` operations on `transactions` or `ledger_entries`.
- Race conditions permitting negative user balances under concurrent requests.
- "SQLite-only" design disguised as PostgreSQL (e.g., skipping Alembic or PostgreSQL-specific concurrency tests in CI).
- Hardcoded secrets or committed `.env` files.

---

## 3. Environment & Technical Constraints

- **Hardware:** 8 GB RAM local dev machine. No mandatory local Docker/Postgres required to run tests during development.
- **Local Machine State (Windows):** Python 3.15.2 and Git are installed; `uv`, `psql`, and `docker` are not currently installed. Local setup must work cleanly with standard `python -m venv` + `pip` + SQLite.
- **Target Runtime:** Python 3.12+ (local verification on Python 3.15.2; Docker and CI targeting Python 3.12/3.13 + PostgreSQL 16).
- **Core Stack:**
  - Web framework: FastAPI + Uvicorn
  - Validation & config: Pydantic v2 + `pydantic-settings`
  - ORM & DB: SQLAlchemy 2.0 (synchronous), `psycopg[binary]` (v3) for PostgreSQL, stdlib `sqlite3` for local lightweight dev/tests
  - Migrations: Alembic
  - Auth & Hashing: `PyJWT` + Argon2id (`pwdlib[argon2]` or `argon2-cffi`; do **not** use deprecated `passlib`)
  - Testing & Quality: Pytest, FastAPI `TestClient` (`httpx`), Ruff
- **Security Hygiene:** Secrets (`SECRET_KEY`, `DATABASE_URL`) loaded exclusively from environment / `.env`. `.env` must be in `.gitignore` and `.geminiignore`. Commit `.env.example` with non-secret placeholders.

---

## 4. Architectural Approaches Considered

| Approach | Description | Trade-offs | Decision |
|---|---|---|---|
| **1. Layered Synchronous FastAPI + SQLAlchemy 2.0** | `routers → services → models → db` using `def` routes, sync `Session`, `psycopg` v3 / `sqlite3`. FastAPI runs sync routes in its threadpool. | Explicit, readable ACID transactions; straightforward Alembic; fast sync `TestClient`; low C-extension/greenlet risk on Python 3.15 Windows. Lower raw I/O concurrency ceiling than async, which is irrelevant because PostgreSQL row locking is the real bottleneck. | **Selected by user** |
| **2. Layered Asynchronous (`async def` + `AsyncSession`)** | Same layers using `sqlalchemy.ext.asyncio`, `asyncpg`, `aiosqlite`, `httpx.AsyncClient`. | Signals asyncio familiarity, but adds `MissingGreenlet` hazards, async Alembic boilerplate, heavier test fixtures, and higher wheel/build risk on Python 3.15 Windows. | Rejected |
| **3. Full Clean / Hexagonal Architecture** | Separate domain entities, abstract repository protocols, mappers decoupled from SQLAlchemy. | Doubles files and boilerplate with no practical benefit here; fights direct SQLAlchemy transaction/locking semantics and violates minimalism. | Rejected |

---

## 5. Domain Model & Database Schema

All primary keys use `UUID` (`sqlalchemy.Uuid(as_uuid=True)` — native `UUID` on PostgreSQL, `CHAR(32)` on SQLite). All timestamps are timezone-aware UTC (`DateTime(timezone=True)`).

### 5.1 `users`
- `id`: `UUID` PK
- `email`: `String(255)` `NOT NULL`, `UNIQUE` (normalized: stripped and lowercased before persistence/lookup)
- `full_name`: `String(120)` `NOT NULL`
- `password_hash`: `String(255)` `NOT NULL` (Argon2id)
- `created_at`: `DateTime(timezone=True)` `NOT NULL`

### 5.2 `accounts`
- `id`: `UUID` PK
- `user_id`: `UUID` FK → `users.id` (`NULLABLE`)
- `account_number`: `String(32)` `NOT NULL`, `UNIQUE`
- `name`: `String(100)` `NOT NULL`
- `currency`: `String(3)` `NOT NULL`, default `'BRL'`
- `balance_cents`: `BigInteger` `NOT NULL`, default `0`
- `is_system`: `Boolean` `NOT NULL`, default `False`
- `is_active`: `Boolean` `NOT NULL`, default `True`
- `created_at`: `DateTime(timezone=True)` `NOT NULL`
- **Constraints:**
  - `CHECK (currency = 'BRL')`
  - `CHECK ((is_system = true AND user_id IS NULL) OR (is_system = false AND user_id IS NOT NULL))`
  - `CHECK (is_system = true OR balance_cents >= 0)`
- **System Settlement Account:** A single deterministic system account (`account_number = 'SYS-EXTERNAL-BRL'`, `name = 'External Settlement (BRL)'`, `is_system = True`, `user_id = NULL`, `currency = 'BRL'`, `balance_cents = 0`) is seeded via an Alembic migration (and ensured by an idempotent seed helper for test suites). User accounts may never have `is_system = True`.

### 5.3 `transactions` (Immutable)
- `id`: `UUID` PK
- `type`: `String(20)` `NOT NULL`
- `amount_cents`: `BigInteger` `NOT NULL`
- `currency`: `String(3)` `NOT NULL`, default `'BRL'`
- `description`: `String(255)` `NULLABLE`
- `initiated_by_user_id`: `UUID` FK → `users.id` `NOT NULL`
- `reversed_transaction_id`: `UUID` FK → `transactions.id` `NULLABLE`, `UNIQUE`
- `created_at`: `DateTime(timezone=True)` `NOT NULL`
- **Constraints:**
  - `CHECK (type IN ('deposit', 'withdraw', 'transfer', 'reversal'))`
  - `CHECK (amount_cents > 0)`
  - `CHECK (currency = 'BRL')`
  - `CHECK ((type = 'reversal' AND reversed_transaction_id IS NOT NULL) OR (type <> 'reversal' AND reversed_transaction_id IS NULL))`

### 5.4 `ledger_entries` (Immutable)
- `id`: `UUID` PK
- `transaction_id`: `UUID` FK → `transactions.id` `NOT NULL` (indexed)
- `account_id`: `UUID` FK → `accounts.id` `NOT NULL` (indexed)
- `direction`: `String(10)` `NOT NULL`
- `amount_cents`: `BigInteger` `NOT NULL` (signed: negative for `debit`, positive for `credit`)
- `balance_after_cents`: `BigInteger` `NOT NULL`
- `created_at`: `DateTime(timezone=True)` `NOT NULL`
- **Constraints & Indexes:**
  - `CHECK (direction IN ('debit', 'credit'))`
  - `CHECK ((direction = 'debit' AND amount_cents < 0) OR (direction = 'credit' AND amount_cents > 0))`
  - `UNIQUE (transaction_id, account_id, direction)`
  - Composite index on `(account_id, created_at DESC, id DESC)` for cursor pagination.

### 5.5 `idempotency_keys`
- `id`: `UUID` PK
- `user_id`: `UUID` FK → `users.id` `NOT NULL`
- `key`: `String(128)` `NOT NULL`
- `endpoint`: `String(100)` `NOT NULL`
- `request_hash`: `String(64)` `NOT NULL` (hex SHA-256 of canonical `endpoint` + request body)
- `response_status_code`: `Integer` `NOT NULL`
- `response_body`: `Text` `NOT NULL` (serialized JSON of `TransactionResponse`)
- `created_at`: `DateTime(timezone=True)` `NOT NULL`
- **Constraints:**
  - `UNIQUE (user_id, key)`

### 5.6 Accounting Rules, Immutability & Invariants
- **Immutability Boundary (Builder Call):** Ledger immutability on `transactions` and `ledger_entries` is enforced at the application/service layer (no `UPDATE`/`DELETE` code paths or endpoints exist for either table; corrections are exclusively append-only `reversal` transactions) alongside relational DB constraints (`CHECK`, `UNIQUE`, `FK`, `NOT NULL`). Dialect-specific `BEFORE UPDATE/DELETE` DB triggers are intentionally omitted to keep Alembic migrations clean and portable across PostgreSQL and SQLite.

For every operation of `amount_cents = N > 0`:
- **Deposit** into active user account `U`: `debit` `SYS-EXTERNAL-BRL` (`-N`), `credit` `U` (`+N`).
- **Withdraw** from active user account `U`: `debit` `U` (`-N`), `credit` `SYS-EXTERNAL-BRL` (`+N`).
- **Transfer** from active user account `A` to active user account `B` (`A != B`): `debit` `A` (`-N`), `credit` `B` (`+N`).
- **Reversal** of original transaction `T` (`deposit`, `withdraw`, or `transfer`):
  - Only `T.initiated_by_user_id` may reverse `T`.
  - `T` cannot itself be a `reversal` (`422`), and cannot already have been reversed (`409` enforced by `UNIQUE(reversed_transaction_id)`).
  - Both accounts involved in `T` must be active (`is_active = True`, else `422 ACCOUNT_INACTIVE`).
  - Creates a new `reversal` transaction with opposite postings on the exact same two accounts (the account originally credited is now debited `-N`, and the account originally debited is now credited `+N`).
  - If the account being debited is a user account, it must currently have `balance_cents >= N` (otherwise `422 Unprocessable Entity` — user balances never go negative).

**System-Wide Invariants (verified in automated tests):**
1. Every transaction has exactly 2 `ledger_entries` whose `amount_cents` sum to `0`.
2. Every account's `balance_cents` equals `SUM(ledger_entries.amount_cents)` for that account.
3. The sum of `balance_cents` across all accounts (users + system) is always `0`.

---

## 6. Transactional Locking & Idempotency Protocol

### 6.1 Single-Transaction Block-and-Replay Idempotency (Builder Call)
All financial mutation endpoints require a non-empty `Idempotency-Key` header (1–128 characters; missing or blank returns `400 Bad Request`).

We use **single-transaction atomic block-and-replay** (no separate `'processing'` state or orphan locks):
1. Compute `request_hash = sha256(canonical_json({"endpoint": endpoint, "payload": validated_payload}))`.
2. Open a single DB transaction (`with session.begin():`).
3. First check for an existing row matching `(user_id, key)`:
   - If found and `existing.request_hash != request_hash`: return `409 Conflict` (`IDEMPOTENCY_KEY_CONFLICT`).
   - If found and `existing.request_hash == request_hash`: replay `(existing.response_status_code, existing.response_body)` with response header `Idempotency-Replayed: true`.
4. If not found, execute the financial mutation (acquiring ordered account locks, validating ownership/active/balance, inserting `transactions` + 2 `ledger_entries`, updating `accounts.balance_cents`) and serialize the `201` `TransactionResponse` JSON.
5. Insert `idempotency_keys(user_id, key, endpoint, request_hash, response_status_code=201, response_body=json)` inside a savepoint (`begin_nested()`):
   - **Normal case:** insert succeeds, outer transaction commits — ledger entries and idempotency record are guaranteed to commit or roll back together atomically.
   - **Concurrent identical retry race on PostgreSQL:** If two concurrent requests with the same `(user_id, key)` both pass step 3 before either commits, the second request's insert blocks on the unique index until TX1 finishes.
     - If TX1 commits: TX2 hits `IntegrityError` on `(user_id, key)`, rolls back its entire uncommitted financial transaction (rolling back TX2's uncommitted ledger changes cleanly), starts a read query to load TX1's committed `idempotency_keys` row, verifies `request_hash` (`409` on mismatch), and replays TX1's `201` response with `Idempotency-Replayed: true`.
     - If TX1 rolls back (e.g., validation failure): TX2's insert succeeds and commits normally.
   - **Domain validation / auth failures (4xx):** roll back the entire transaction without committing an `idempotency_keys` row, so the client is not permanently locked out by a bad request.

*Note on order of insert vs mutation:* To minimize wasted work under concurrent duplicate retries on PostgreSQL, the service inserts a placeholder `idempotency_keys` row (`response_status_code=201`, `response_body=""`) at the start of the transaction inside a savepoint, executes the mutation, then updates `response_body` on that same uncommitted row before the single atomic `COMMIT`. Under `READ COMMITTED`, TX2 blocks immediately on the unique index before touching `accounts` locks; if TX1 commits, TX2 catches `IntegrityError`, rolls back the savepoint, reads TX1's committed `idempotency_keys` row, verifies `request_hash`, and replays `201` with `Idempotency-Replayed: true`. If TX1 fails and rolls back, no row is ever persisted.

### 6.2 Deadlock Prevention
Whenever a mutation touches two accounts (`account_1`, `account_2`), always lock both rows in a single query ordered deterministically by primary key:
```sql
SELECT * FROM accounts WHERE id IN (:id1, :id2) ORDER BY id ASC FOR UPDATE
```
This eliminates AB-BA deadlocks during concurrent opposing transfers (`A -> B` and `B -> A`). On SQLite, SQLAlchemy safely omits/ignores `FOR UPDATE` while SQLite serializes writes at the database level.

---

## 7. API Surface (`/api/v1`)

### Health
- `GET /health` → `200 OK` (`{"status": "ok", "database": "ok"}`; returns `503` if `SELECT 1` fails).

### Authentication
- `POST /api/v1/auth/register` → `201 Created`  
  Body: `{email, full_name, password (min 8 chars)}` → returns `{id, email, full_name, created_at}`. Duplicate email → `409 Conflict`.
- `POST /api/v1/auth/login` → `200 OK`  
  Body: `{email, password}` → returns `{access_token, token_type: "bearer", expires_in}`. Invalid credentials → `401 Unauthorized`.
- `GET /api/v1/auth/me` *(Bearer JWT)* → `200 OK` `{id, email, full_name, created_at}`.

### Accounts *(all require Bearer JWT)*
- `POST /api/v1/accounts` → `201 Created`  
  Body: `{name, currency?: "BRL"}` → returns created account (`id`, `account_number`, `name`, `currency`, `balance_cents`, `is_active`, `created_at`). Users may own multiple accounts.
- `GET /api/v1/accounts` → `200 OK` list of accounts owned by the authenticated user.
- `GET /api/v1/accounts/{account_id}` → `200 OK` account details. `404` if nonexistent; `403` if owned by another user or system account.
- `POST /api/v1/accounts/{account_id}/deactivate` → `200 OK` *(Builder Call)*  
  Deactivates (`is_active = False`) an owned account so no new deposits, withdrawals, transfers, or reversals can touch it. Requires `balance_cents == 0` (returns `422 NON_ZERO_BALANCE` if balance > 0; idempotent `200 OK` if already inactive; `403` if not owned; `404` if nonexistent).
- `GET /api/v1/accounts/{account_id}/statement` → `200 OK` cursor-paginated ledger entries for the account.
  - Authorization: must own `account_id` (`404`/`403`).
  - Query params:
    - `limit`: int, default `20`, range `1..100`
    - `cursor`: optional opaque base64url token encoding `(created_at, id)`
    - `type`: optional filter (`deposit|withdraw|transfer|reversal`)
    - `date_from`, `date_to`: optional ISO-8601 UTC datetimes
  - Ordering: `(created_at DESC, id DESC)`.
  - Response: `{items: [{entry_id, transaction_id, type, direction, amount_cents, balance_after_cents, description, created_at}], next_cursor: str | null, has_more: bool}`.
  - Invalid cursor returns `400 Bad Request`.

### Transactions *(all require Bearer JWT; mutations require `Idempotency-Key` header)*
All 5 transaction endpoints (`deposit`, `withdraw`, `transfer`, `reverse`, and `GET /transactions/{transaction_id}`) return the same **`TransactionResponse`** schema *(Builder Call)*:
```json
{
  "id": "uuid",
  "type": "transfer",
  "amount_cents": 5000,
  "currency": "BRL",
  "description": "Rent split",
  "initiated_by_user_id": "uuid",
  "reversed_transaction_id": null,
  "created_at": "2026-11-25T21:00:00Z",
  "entries": [
    {
      "id": "uuid",
      "account_id": "uuid",
      "direction": "debit",
      "amount_cents": -5000,
      "created_at": "2026-11-25T21:00:00Z"
    },
    {
      "id": "uuid",
      "account_id": "uuid",
      "direction": "credit",
      "amount_cents": 5000,
      "created_at": "2026-11-25T21:00:00Z"
    }
  ]
}
```
- **Privacy rule:** `balance_after_cents` is intentionally **excluded** from `TransactionResponse` (and therefore from `idempotency_keys.response_body`) so counterparties on P2P transfers cannot probe each other's balances and callers cannot see `SYS-EXTERNAL-BRL` platform totals. `balance_after_cents` is exposed exclusively via the owner-scoped `GET /api/v1/accounts/{account_id}/statement` endpoint.
- `POST /api/v1/transactions/deposit` → `201 Created` (`TransactionResponse`)  
  Body: `{account_id, amount_cents (> 0), description?}`. Authenticated user must own `account_id` and it must be active.
- `POST /api/v1/transactions/withdraw` → `201 Created` (`TransactionResponse`)  
  Body: `{account_id, amount_cents (> 0), description?}`. Authenticated user must own `account_id`, it must be active, and `balance_cents >= amount_cents` (else `422`).
- `POST /api/v1/transactions/transfer` → `201 Created` (`TransactionResponse`)  
  Body: `{from_account_id, to_account_id, amount_cents (> 0), description?}`. Authenticated user must own `from_account_id`; `from_account_id != to_account_id` (`422`); `to_account_id` must exist (`404`), be active (`422`), and not be a system account (`422`); `from_account.balance_cents >= amount_cents` (`422`).
- `POST /api/v1/transactions/{transaction_id}/reverse` → `201 Created` (`TransactionResponse`)  
  Body (optional): `{description?}`. Authenticated user must be `initiated_by_user_id` (`403`, or `404` if nonexistent). Both involved accounts must be active (`422`). Rejects reversing a reversal (`422`), already-reversed transaction (`409`), or insufficient funds on the account to be debited (`422`).
- `GET /api/v1/transactions/{transaction_id}` → `200 OK` (`TransactionResponse`)  
  Authorized if user initiated the transaction or owns either involved account (`403` otherwise; `404` if nonexistent).

### Error Response Contract
All domain and HTTP errors return a predictable JSON shape:
```json
{
  "error": {
    "code": "INSUFFICIENT_FUNDS",
    "message": "Account does not have sufficient balance."
  }
}
```
Pydantic request validation errors return `422 Unprocessable Entity` with structured validation details. Strict Pydantic v2 models (`ConfigDict(extra="forbid")` on request bodies, `StrictInt` for `amount_cents` so floats like `100.5` or strings like `"100"` are rejected).

---

## 8. Testing, Packaging & CI

### Testing Strategy (`pytest`)
- **Database portability:** Test suite accepts `DATABASE_URL` via environment variable. Defaults to a clean local SQLite database for zero-RAM-overhead local runs; CI sets `DATABASE_URL` to PostgreSQL 16.
- **Coverage areas:**
  1. Auth flow (register, duplicate email, login, invalid password, missing/expired/invalid JWT, `/me`).
  2. Account creation, listing, ownership isolation (`403`), non-existent account (`404`).
  3. Deposit, withdraw, self-transfer, P2P transfer, reversal, double-reversal rejection, reversing a reversal rejection, insufficient funds, strict integer validation (`float` rejected).
  4. Double-entry invariants (zero-sum per transaction, `balance_cents == SUM(entries)`, global sum == 0).
  5. Idempotency (missing header `400`, identical retry replays `201` with `Idempotency-Replayed: true` without double-charging, different payload with same key returns `409`, different user with same key succeeds independently, failed `422` attempt does not lock the key).
  6. Statement cursor pagination (multi-page traversal with no gaps/duplicates even when new transactions arrive mid-pagination, filters by `type` and date range, invalid cursor `400`).
  7. PostgreSQL-specific concurrency tests (automatically executed when running on PostgreSQL in CI): parallel withdrawals preventing overdraft, parallel opposing transfers (`A -> B` and `B -> A`) without deadlocks, parallel identical `Idempotency-Key` retries executing exactly once.

### Packaging & CI
- `Dockerfile`: multi-stage lean image (`python:3.12-slim`), non-root user, installs dependencies via `pyproject.toml`, runs `uvicorn`.
- `docker-compose.yml`: `db` (`postgres:16-alpine` with healthcheck) + `api` (runs `alembic upgrade head` before starting `uvicorn`).
- `.github/workflows/ci.yml`: runs on `push` and `pull_request` — installs project, runs `ruff check` & `ruff format --check`, starts `postgres:16-alpine` service, runs `alembic upgrade head`, runs `pytest` against PostgreSQL.
- `README.md`: clean English technical documentation covering architecture, double-entry model, idempotency semantics, local `venv` setup, Docker usage, and example `curl` flows.

---

## 9. Left to the Builder

The following implementation details are intentionally left to the implementation plan/builder:
- Exact package directory layout (`src/ledger_api/...` vs `app/...`) and module split inside routers/services/models/schemas.
- Exact `account_number` generation format (provided it is deterministic-length, unique, and distinguishable from `SYS-EXTERNAL-BRL`).
- Exact JWT expiration default (recommended: 60 minutes, configurable via `ACCESS_TOKEN_EXPIRE_MINUTES`) and algorithm (`HS256`).
- Specific versions of dependencies compatible with both Python 3.12/3.13 (CI/Docker) and Python 3.15.2 (local Windows dev).
- Test fixture structure and database cleanup strategy between tests.
