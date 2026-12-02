CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    balance_cents INTEGER NOT NULL CHECK (balance_cents BETWEEN 0 AND 100000000000000)
);

CREATE TABLE IF NOT EXISTS transfers (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    source_account_id TEXT NOT NULL REFERENCES accounts(id),
    destination_account_id TEXT NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    created_at TEXT NOT NULL,
    CHECK (source_account_id <> destination_account_id)
);

CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    transfer_id TEXT REFERENCES transfers(id),
    kind TEXT NOT NULL CHECK (kind IN ('opening', 'debit', 'credit')),
    delta_cents INTEGER NOT NULL,
    balance_after_cents INTEGER NOT NULL CHECK (balance_after_cents >= 0),
    created_at TEXT NOT NULL,
    CHECK (
        (kind = 'opening' AND transfer_id IS NULL AND delta_cents >= 0)
        OR (kind = 'debit' AND transfer_id IS NOT NULL AND delta_cents < 0)
        OR (kind = 'credit' AND transfer_id IS NOT NULL AND delta_cents > 0)
    ),
    UNIQUE (transfer_id, kind)
);

CREATE INDEX IF NOT EXISTS entries_by_account ON entries(account_id, id);
