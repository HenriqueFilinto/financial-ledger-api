# Financial Double-Entry Ledger API

[![CI](https://github.com/HenriqueFilinto/financial-ledger-api/actions/workflows/ci.yml/badge.svg)](https://github.com/HenriqueFilinto/financial-ledger-api/actions/workflows/ci.yml)

A production-oriented financial REST API built with **FastAPI**, **SQLAlchemy 2.0**, **PostgreSQL 16**, **Alembic**, **Pydantic v2**, and **Pytest**.

Rather than modeling money as a mutable `balance` column updated by naive CRUD endpoints, this project implements an **immutable double-entry accounting ledger** with exact integer cent arithmetic, database-enforced invariants, deadlock-free row locking, and atomic `Idempotency-Key` replay protection.

---

## Why This Goes Beyond a Standard CRUD

| Naive CRUD API | Financial Double-Entry Ledger API |
|---|---|
| Floating-point amounts (`float`) causing rounding drift | Exact signed 64-bit integer cents (`BigInteger`) + Pydantic `StrictInt` (rejects `float`, `str`, `bool`, and 64-bit overflow) |
| Overwrites a single `balance` column with no audit trail | Immutable `transactions` + zero-sum `ledger_entries` (`SUM == 0` per transaction and across the entire database) |
| Duplicate charges on client/network retries | Single-transaction atomic `Idempotency-Key` block-and-replay (`Idempotency-Replayed: true` on retry, `409` on payload mismatch) |
| Concurrent withdrawals cause overdrafts; opposing transfers deadlock | Deterministic ascending UUID row locks (`SELECT ... ORDER BY id ASC FOR UPDATE`) verified by multi-threaded PostgreSQL tests in CI |
| Edits or deletes past records to fix mistakes | Append-only history; corrections are recorded as `reversal` transactions (`UNIQUE(reversed_transaction_id)` prevents double reversals) |
| `OFFSET/LIMIT` pagination breaks when new rows arrive | Keyset cursor pagination on `(created_at DESC, id DESC)` with stable traversal under concurrent inserts |

---

## Architecture & Request Lifecycle

```mermaid
flowchart LR
    Client["HTTP Client"] --> Router["FastAPI Routers<br/>(Pydantic v2 Strict Validation)"]
    Router --> Auth["Auth & Guards<br/>(Argon2id + PyJWT + Idempotency-Key)"]
    Auth --> Idem["Atomic Idempotency Executor<br/>(Savepoint + Unique Index)"]
    Idem --> Ledger["Double-Entry Ledger Service<br/>(Ordered FOR UPDATE Locks)"]
    Ledger --> DB[("PostgreSQL 16 / SQLite<br/>(CHECK, UNIQUE, FK Constraints)")]
```

### Project Layout

```text
├── alembic/                       # Versioned schema migrations + SYS-EXTERNAL-BRL seed
├── docs/superpowers/              # Architecture design spec & implementation plan
├── src/ledger_api/
│   ├── api/
│   │   ├── deps.py                # DB session, Bearer JWT auth, Idempotency-Key header guard
│   │   └── routers/               # auth, accounts (incl. statement), transactions
│   ├── models/                    # SQLAlchemy 2.0 ORM models + relational constraints
│   ├── schemas/                   # Strict Pydantic v2 request/response contracts
│   ├── services/                  # auth, accounts, idempotency, double-entry ledger, statement
│   ├── config.py                  # pydantic-settings (.env / env vars)
│   ├── db.py                      # Engine, UTCDateTime portable type, SQLite PRAGMA/BEGIN hooks
│   ├── errors.py                  # Unified JSON error envelope for domain + HTTP errors
│   ├── security.py                # Argon2id password hashing + PyJWT token signing/verification
│   └── main.py                    # FastAPI app factory & /health endpoint
├── tests/                         # 45 tests: integration, constraints, idempotency, pagination, Postgres concurrency
├── Dockerfile                     # Multi-stage lean python:3.12-slim non-root image
├── docker-compose.yml             # PostgreSQL 16 + API with automatic Alembic migration
└── .github/workflows/ci.yml       # Ruff lint/format + Alembic + Pytest against PostgreSQL 16
```

---

## How It Works

### 1. Double-Entry Accounting & Mathematical Invariants

Every financial operation of `amount_cents = N > 0` produces **1 immutable `transactions` row** and **2 immutable signed `ledger_entries` rows** (`debit` is strictly `-N`, `credit` is strictly `+N`). External inflows and outflows settle against a deterministic system account (`SYS-EXTERNAL-BRL`, `is_system = true`, `user_id = NULL`), which is seeded by the initial Alembic migration.

| Operation | Debit Leg (`-N`) | Credit Leg (`+N`) | Rules Enforced |
|---|---|---|---|
| **Deposit** | `SYS-EXTERNAL-BRL` | User account `U` | Caller owns `U`; `U` is active |
| **Withdraw** | User account `U` | `SYS-EXTERNAL-BRL` | Caller owns `U`; `U` is active; `U.balance_cents >= N` |
| **Transfer** | Source account `A` | Destination account `B` | Caller owns `A`; `A != B`; `B` exists, is active, non-system; `A.balance_cents >= N` |
| **Reversal** | Originally credited account | Originally debited account | Only original initiator; cannot reverse a reversal (`422`); at-most-once (`409`); both accounts active; debited user account has sufficient funds |

**System-wide invariants verified by automated tests:**
1. For every transaction: `COUNT(ledger_entries) == 2` and `SUM(ledger_entries.amount_cents) == 0`.
2. For every account (user and system): `accounts.balance_cents == SUM(ledger_entries.amount_cents)`.
3. Across the entire database: `SUM(accounts.balance_cents) == 0`.

> **Balance Privacy Rule:** `balance_after_cents` is stored on every `ledger_entries` row for fast, auditable statements, but is **intentionally excluded** from all transaction endpoints (`POST /transactions/*`, `GET /transactions/{id}`). This prevents counterparty balance probing on P2P transfers and hides total platform liquidity (`SYS-EXTERNAL-BRL`). `balance_after_cents` is exposed exclusively via the owner-scoped `GET /api/v1/accounts/{account_id}/statement` endpoint.

---

### 2. Atomic `Idempotency-Key` Protocol (Block-and-Replay)

Every financial mutation requires a non-empty `Idempotency-Key` header (`1..128` characters; missing or blank returns `400 INVALID_IDEMPOTENCY_KEY` before querying the database). Keys are scoped per `(user_id, key)` and bound to a SHA-256 hash of `(endpoint, canonical_request_payload)`.

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Ledger API
    participant DB as PostgreSQL

    C->>API: POST /transactions/deposit (Idempotency-Key: k1)
    API->>DB: BEGIN + SAVEPOINT + INSERT idempotency_keys(user_id, k1, hash)
    alt New Key
        API->>DB: Lock accounts (ORDER BY id ASC FOR UPDATE) + Post double-entry
        alt Domain Error (4xx)
            API->>DB: ROLLBACK (key NOT committed; safe to fix and retry)
            API-->>C: 4xx Error JSON
        else Success
            API->>DB: Update response_body + COMMIT (ledger + key atomic)
            API-->>C: 201 Created
        end
    else Key Already Exists (or Concurrent Duplicate Unblocks on Unique Index)
        API->>DB: ROLLBACK savepoint + SELECT committed idempotency_keys
        alt Payload/Endpoint Hash Matches
            API-->>C: 201 Created (Idempotency-Replayed: true, exact original body)
        else Payload/Endpoint Hash Mismatches
            API-->>C: 409 Conflict (IDEMPOTENCY_KEY_CONFLICT)
        end
    end
```

Because the ledger rows and the `idempotency_keys` record commit in the **same database transaction**, there are no orphan `"processing"` locks if a worker crashes mid-request.

---

### 3. Concurrency & Deadlock Safety

Whenever a transaction touches two accounts, the ledger service locks both rows in a **single query ordered by ascending primary key**:

```sql
SELECT * FROM accounts WHERE id IN (:id1, :id2) ORDER BY id ASC FOR UPDATE
```

- **Overdraft prevention:** Parallel withdrawals serialize on the account row lock; once balance is depleted, remaining requests cleanly fail with `422 INSUFFICIENT_FUNDS`.
- **Deadlock elimination:** Simultaneous opposing transfers (`A -> B` and `B -> A`) always acquire locks in the exact same UUID order, eliminating AB-BA deadlocks.
- **Concurrent duplicate reversals:** `reverse_transaction` re-checks `reversed_transaction_id` *after* acquiring account locks (backed by `UNIQUE(reversed_transaction_id)`), deterministically returning `201` for the winner and `409 ALREADY_REVERSED` for competitors.

---

### 4. Database Schema & Relational Constraints

| Table | Key Columns | Enforced Constraints & Indexes |
|---|---|---|
| `users` | `id`, `email`, `full_name`, `password_hash`, `created_at` | `UNIQUE INDEX(email)` (normalized lowercase) |
| `accounts` | `id`, `user_id`, `account_number`, `name`, `currency`, `balance_cents`, `is_system`, `is_active` | `UNIQUE(account_number)`, `CHECK(currency = 'BRL')`, `CHECK((is_system AND user_id IS NULL) OR (NOT is_system AND user_id IS NOT NULL))`, `CHECK(is_system OR balance_cents >= 0)` |
| `transactions` | `id`, `type`, `amount_cents`, `currency`, `description`, `initiated_by_user_id`, `reversed_transaction_id` | `CHECK(type IN (...))`, `CHECK(amount_cents > 0)`, `CHECK(currency = 'BRL')`, `UNIQUE(reversed_transaction_id)`, `CHECK` tying `type = 'reversal'` to `reversed_transaction_id` |
| `ledger_entries` | `id`, `transaction_id`, `account_id`, `direction`, `amount_cents`, `balance_after_cents`, `created_at` | `CHECK(direction IN ('debit','credit'))`, `CHECK((debit AND amount < 0) OR (credit AND amount > 0))`, `UNIQUE(transaction_id, account_id, direction)`, composite index `(account_id, created_at, id)` |
| `idempotency_keys` | `id`, `user_id`, `key`, `endpoint`, `request_hash`, `response_status_code`, `response_body` | `UNIQUE(user_id, key)` |

---

## API Reference

All domain and HTTP errors return a consistent JSON envelope:

```json
{
  "error": {
    "code": "INSUFFICIENT_FUNDS",
    "message": "Account does not have sufficient balance for this withdrawal."
  }
}
```

| Method | Endpoint | Auth | `Idempotency-Key` | Purpose |
|---|---|---|---|---|
| `GET` | `/health` | — | — | Liveness + DB connectivity check (`200` / `503`) |
| `POST` | `/api/v1/auth/register` | — | — | Register user (Argon2id hash, normalized email) |
| `POST` | `/api/v1/auth/login` | — | — | Authenticate and return JWT bearer token |
| `GET` | `/api/v1/auth/me` | Bearer | — | Return authenticated user profile |
| `POST` | `/api/v1/accounts` | Bearer | — | Create active BRL account (`balance_cents = 0`) |
| `GET` | `/api/v1/accounts` | Bearer | — | List accounts owned by caller |
| `GET` | `/api/v1/accounts/{account_id}` | Bearer | — | Get owned account details (`403` if not owned) |
| `POST` | `/api/v1/accounts/{account_id}/deactivate` | Bearer | — | Deactivate owned account (requires `balance_cents == 0`) |
| `GET` | `/api/v1/accounts/{account_id}/statement` | Bearer | — | Cursor-paginated statement (`limit`, `cursor`, `type`, `date_from`, `date_to`) |
| `POST` | `/api/v1/transactions/deposit` | Bearer | Required | Credit owned account from `SYS-EXTERNAL-BRL` |
| `POST` | `/api/v1/transactions/withdraw` | Bearer | Required | Debit owned account to `SYS-EXTERNAL-BRL` |
| `POST` | `/api/v1/transactions/transfer` | Bearer | Required | Transfer from owned account to another active user account |
| `POST` | `/api/v1/transactions/{transaction_id}/reverse` | Bearer | Required | Append-only reversal (original initiator only, at-most-once) |
| `GET` | `/api/v1/transactions/{transaction_id}` | Bearer | — | View transaction + entries (initiator or involved account owner) |

---

## Quickstart

### Option 1 — Local Lightweight Setup (`venv` + SQLite, Low RAM)

Ideal for local development without running Docker or a local Postgres daemon:

```bash
git clone https://github.com/HenriqueFilinto/financial-ledger-api.git
cd financial-ledger-api

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
cp .env.example .env
# Edit .env and set SECRET_KEY to a random string (>= 32 characters)

alembic upgrade head
uvicorn ledger_api.main:app --reload
```

Open Swagger UI at `http://localhost:8000/docs`.

### Option 2 — Evaluator Setup (Docker Compose + PostgreSQL 16)

```bash
docker compose up --build
```

Starts `postgres:16-alpine`, waits for healthcheck, runs `alembic upgrade head`, and exposes the API on `http://localhost:8000`.

---

## End-to-End `curl` Walkthrough

```bash
# 1. Register and authenticate
curl -s -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","full_name":"Alice Silva","password":"StrongPassword123!"}'

TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"StrongPassword123!"}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# 2. Create two accounts
ACC_1=$(curl -s -X POST http://localhost:8000/api/v1/accounts \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Main Checking"}' | python -c "import sys,json; print(json.load(sys.stdin)['id'])")

ACC_2=$(curl -s -X POST http://localhost:8000/api/v1/accounts \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Reserve"}' | python -c "import sys,json; print(json.load(sys.stdin)['id'])")

# 3. Deposit R$ 150.00 (15000 cents)
curl -s -X POST http://localhost:8000/api/v1/transactions/deposit \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: dep-001" \
  -H "Content-Type: application/json" \
  -d "{\"account_id\":\"$ACC_1\",\"amount_cents\":15000,\"description\":\"Initial deposit\"}"

# 4. Retry with the exact same Idempotency-Key (returns cached 201 + Idempotency-Replayed: true)
curl -i -X POST http://localhost:8000/api/v1/transactions/deposit \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: dep-001" \
  -H "Content-Type: application/json" \
  -d "{\"account_id\":\"$ACC_1\",\"amount_cents\":15000,\"description\":\"Initial deposit\"}"

# 5. Transfer R$ 40.00 (4000 cents) from ACC_1 to ACC_2
TX_ID=$(curl -s -X POST http://localhost:8000/api/v1/transactions/transfer \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: tr-001" \
  -H "Content-Type: application/json" \
  -d "{\"from_account_id\":\"$ACC_1\",\"to_account_id\":\"$ACC_2\",\"amount_cents\":4000,\"description\":\"Savings split\"}" \
  | python -c "import sys,json; print(json.load(sys.stdin)['id'])")

# 6. Query cursor-paginated statement with running balance_after_cents
curl -s "http://localhost:8000/api/v1/accounts/$ACC_1/statement?limit=10" \
  -H "Authorization: Bearer $TOKEN"

# 7. Reverse the transfer (append-only compensating transaction)
curl -s -X POST "http://localhost:8000/api/v1/transactions/$TX_ID/reverse" \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: rev-001" \
  -H "Content-Type: application/json" \
  -d '{"description":"Undo split"}'
```

---

## Testing & Continuous Integration

Run linting, formatting checks, and tests locally:

```bash
ruff check .
ruff format --check .
pytest -v
```

### Test Suite Breakdown (45 Tests)
- **Health & Error Contract (`tests/test_health.py`):** DB liveness (`200`/`503`) and unified error envelope for framework `404`/`405`.
- **Schema & Migrations (`tests/test_models_and_migrations.py`):** `alembic upgrade head`, zero-drift `compare_metadata` verification, and direct DB `CHECK`/`UNIQUE` constraint tests.
- **Authentication (`tests/test_auth.py`):** email normalization, duplicate rejection (`409`), Argon2id login, expired/tampered/missing JWT (`401`).
- **Accounts (`tests/test_accounts.py`):** multi-account creation, currency/extra-field validation, ownership isolation (`403`/`404`), zero-balance deactivation rules.
- **Ledger & Reversals (`tests/test_transactions.py`):** deposit, withdraw, P2P & self-transfer, reversals, 64-bit integer overflow protection, post-lock reversal race handling, privacy rules, and global zero-sum invariants.
- **Idempotency (`tests/test_idempotency.py`):** invalid/oversized key rejection (`400`), exact replay (`Idempotency-Replayed: true`), payload/endpoint conflict (`409`), per-user scoping, rollback on `422`.
- **Cursor Statement (`tests/test_statement.py`):** newest-first ordering, running `balance_after_cents`, stability under mid-pagination inserts, identical-timestamp tie-breaking, `type` and date-range filters.
- **PostgreSQL Concurrency (`tests/test_concurrency.py` — executed in CI against `postgres:16-alpine`):**
  - 10 parallel withdrawals racing a `5000`-cent account (exactly `2` succeed, `8` get `422`, zero overdraft).
  - 10 parallel opposing transfers (`A -> B` and `B -> A`) with zero deadlocks.
  - 5 parallel requests sharing one `Idempotency-Key` executing once and replaying 4 times.
  - 5 parallel reversals of the same transaction returning one `201` and four `409 ALREADY_REVERSED`.
