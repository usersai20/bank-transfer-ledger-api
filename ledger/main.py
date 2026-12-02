import os
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field


MAX_BALANCE = 100_000_000_000_000
SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")


class NewAccount(BaseModel):
    opening_balance_cents: int = Field(default=0, strict=True, ge=0, le=MAX_BALANCE)


class TransferRequest(BaseModel):
    source_account_id: UUID
    destination_account_id: UUID
    amount_cents: int = Field(strict=True, gt=0, le=MAX_BALANCE)


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_app(database_path: Optional[Path] = None) -> FastAPI:
    path = Path(database_path or os.environ.get("LEDGER_DB_PATH", "data/ledger.sqlite3"))

    @contextmanager
    def database(write: bool = False):
        with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if not write:
                yield connection
                return

            try:
                # Serialize writers before checking balances or looking up retry keys.
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    @asynccontextmanager
    async def lifespan(_):
        path.parent.mkdir(parents=True, exist_ok=True)
        with database() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
        yield

    app = FastAPI(title="Bank Transfer Ledger API", lifespan=lifespan)

    def account(connection, account_id):
        row = connection.execute(
            "SELECT id, balance_cents FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"Account {account_id} not found.")
        return dict(row)

    @app.post("/accounts", status_code=201)
    def open_account(request: NewAccount):
        account_id = str(uuid4())
        balance = request.opening_balance_cents
        with database(write=True) as connection:
            connection.execute("INSERT INTO accounts VALUES (?, ?)", (account_id, balance))
            connection.execute(
                """INSERT INTO entries (account_id, kind, delta_cents, balance_after_cents, created_at)
                   VALUES (?, 'opening', ?, ?, ?)""",
                (account_id, balance, balance, timestamp()),
            )
        return {"id": account_id, "balance_cents": balance}

    @app.get("/accounts/{account_id}")
    def get_account(account_id: UUID):
        with database() as connection:
            return account(connection, str(account_id))

    @app.get("/accounts/{account_id}/entries")
    def get_entries(
        account_id: UUID, limit: int = Query(50, ge=1, le=100),
        after: int = Query(0, ge=0, le=2**63 - 1),
    ):
        with database() as connection:
            account(connection, str(account_id))
            rows = connection.execute(
                """SELECT id, transfer_id, kind, delta_cents, balance_after_cents, created_at
                   FROM entries WHERE account_id = ? AND id > ? ORDER BY id LIMIT ?""",
                (str(account_id), after, limit + 1),
            ).fetchall()
        entries = [dict(row) for row in rows[:limit]]
        return {"entries": entries, "next_after": entries[-1]["id"] if len(rows) > limit else None}

    @app.post("/transfers", status_code=201, responses={200: {"description": "Idempotent replay"}})
    def transfer(
        request: TransferRequest, response: Response,
        idempotency_key: str = Header(..., min_length=1, max_length=128, pattern=r"^[!-~]+$"),
    ):
        source = str(request.source_account_id)
        destination = str(request.destination_account_id)
        amount = request.amount_cents
        if source == destination:
            raise HTTPException(422, "Source and destination accounts must differ.")

        with database(write=True) as connection:
            previous = connection.execute(
                """SELECT id, source_account_id, destination_account_id, amount_cents, created_at
                   FROM transfers WHERE idempotency_key = ?""", (idempotency_key,)
            ).fetchone()
            if previous is not None:
                if (previous["source_account_id"], previous["destination_account_id"],
                        previous["amount_cents"]) != (source, destination, amount):
                    raise HTTPException(409, "Idempotency key belongs to a different transfer.")
                response.status_code = 200
                return dict(previous)

            source_balance = account(connection, source)["balance_cents"] - amount
            destination_balance = account(connection, destination)["balance_cents"] + amount
            if source_balance < 0:
                raise HTTPException(409, "Insufficient funds.")
            if destination_balance > MAX_BALANCE:
                raise HTTPException(409, "Destination balance would exceed the account limit.")

            transfer_id, created_at = str(uuid4()), timestamp()
            connection.execute(
                """INSERT INTO transfers
                   (id, idempotency_key, source_account_id, destination_account_id, amount_cents, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (transfer_id, idempotency_key, source, destination, amount, created_at),
            )
            connection.executemany("UPDATE accounts SET balance_cents = ? WHERE id = ?", [
                (source_balance, source), (destination_balance, destination),
            ])
            connection.executemany(
                """INSERT INTO entries
                   (account_id, transfer_id, kind, delta_cents, balance_after_cents, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(source, transfer_id, "debit", -amount, source_balance, created_at),
                 (destination, transfer_id, "credit", amount, destination_balance, created_at)],
            )
            return {
                "id": transfer_id, "source_account_id": source, "destination_account_id": destination,
                "amount_cents": amount, "created_at": created_at,
            }

    return app


app = create_app()
