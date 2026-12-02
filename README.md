# Bank Transfer Ledger API

A Python portfolio project that moves simulated funds between mock accounts. Built with FastAPI, SQLite, and pytest. All monetary values are integer cents in one currency.

## Run locally

Use Python 3.9 or later. From the repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest
python -m uvicorn ledger.main:app
```

Open `http://127.0.0.1:8000/docs` for interactive API documentation. The app creates its SQLite file at `data/ledger.sqlite3` unless you set `LEDGER_DB_PATH`.

In a second terminal, run `python3 demo.py`. The demo creates two accounts with USD 100 and USD 20, transfers USD 30, and prints the resulting USD 70 and USD 50 balances. Replaying the same request returns the original transfer and leaves the entries and balances unchanged.

## API

| Method and path | Behavior |
| --- | --- |
| `POST /accounts` | Creates a mock account with an optional nonnegative `opening_balance_cents` and records its opening entry. |
| `GET /accounts/{account_id}` | Returns the account's current balance in cents. |
| `GET /accounts/{account_id}/entries` | Lists entries in posting order. Pass `next_after` as `after` to continue. |
| `POST /transfers` | Posts a debit and credit for the requested `amount_cents`. Requires an `Idempotency-Key` header. |

A successful new transfer returns HTTP 201. Replaying its key with the same source, destination, and amount returns HTTP 200 with the original response. Reusing the key with different transfer details or attempting to overdraw an account returns HTTP 409. Failed transfers release their key for retry. Use a unique key for every new transfer.

## How a transfer posts

SQLite acquires a write lock with `BEGIN IMMEDIATE` before reading the retry key or balances. The API then validates the accounts, inserts the transfer, updates both balances, and writes equal and opposite ledger entries in one transaction. If any write fails, SQLite rolls the whole transfer back.

Opening balances are synthetic funding entries. The debit/credit invariant applies to transfers between accounts. This local demo uses simulated funds and has no bank or payment-network integration.

The tests cover exact amounts, duplicate requests, key conflicts, concurrent attempts to spend the same balance, history pagination, and rollback after a simulated credit-write failure.
