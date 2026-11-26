-- Sandbox schema. The database is rebuilt from this file on every start
-- (locally and on Fly), so there are no migrations.
-- Amounts are integer cents. Times are ISO 8601 UTC text from app.clock.to_iso,
-- fixed width, so they sort correctly as strings.

CREATE TABLE IF NOT EXISTS merchant (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

-- One money movement (a sale, a payout hold, ...). Its entries sum to zero.
CREATE TABLE IF NOT EXISTS ledger_txn (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN (
                    'sale', 'payout_hold', 'payout_paid', 'payout_release')),
    payout_id   TEXT,
    created_at  TEXT NOT NULL
);

-- One line of a ledger transaction. "Entry" means this, and nothing else.
-- Merchant accounts carry a merchant_id; platform accounts don't.
CREATE TABLE IF NOT EXISTS ledger_entry (
    id            INTEGER PRIMARY KEY,
    txn_id        INTEGER NOT NULL REFERENCES ledger_txn (id),
    account       TEXT NOT NULL,
    merchant_id   TEXT REFERENCES merchant (id),
    amount_cents  INTEGER NOT NULL CHECK (typeof(amount_cents) = 'integer' AND amount_cents <> 0),
    CHECK (
        (account IN ('pending', 'available', 'payouts_in_transit') AND merchant_id IS NOT NULL)
        OR
        (account IN ('card_clearing', 'rtr_settlement', 'eft_settlement') AND merchant_id IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS ledger_entry_by_merchant ON ledger_entry (merchant_id, account);
CREATE INDEX IF NOT EXISTS ledger_txn_by_kind_time ON ledger_txn (kind, created_at);

-- Append-only, enforced by the database: a correction is a new reversing
-- transaction, never an edit.
CREATE TRIGGER IF NOT EXISTS ledger_entry_no_update BEFORE UPDATE ON ledger_entry
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_entry_no_delete BEFORE DELETE ON ledger_entry
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_txn_no_update BEFORE UPDATE ON ledger_txn
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_txn_no_delete BEFORE DELETE ON ledger_txn
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
