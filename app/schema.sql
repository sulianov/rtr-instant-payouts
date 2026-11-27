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

-- ---------------------------------------------------------------------------
-- Payouts
-- ---------------------------------------------------------------------------

-- The merchant's registered payout bank account. Fake data only.
-- A separate table (not columns on merchant) so account changes and the
-- cooling-off rule can be added without reshaping.
CREATE TABLE IF NOT EXISTS bank_account (
    id              TEXT PRIMARY KEY,
    merchant_id     TEXT NOT NULL REFERENCES merchant (id),
    institution_id  TEXT NOT NULL,
    account_number  TEXT NOT NULL,
    holder_name     TEXT NOT NULL,
    added_at        TEXT NOT NULL
);

-- The rail-agnostic parent. Owns the ledger hold and the Idempotency-Key.
CREATE TABLE IF NOT EXISTS payout (
    id               TEXT PRIMARY KEY,
    merchant_id      TEXT NOT NULL REFERENCES merchant (id),
    bank_account_id  TEXT REFERENCES bank_account (id),
    amount_cents     INTEGER NOT NULL CHECK (typeof(amount_cents) = 'integer' AND amount_cents > 0),
    speed            TEXT NOT NULL CHECK (speed IN ('instant', 'standard')),
    status           TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,
    -- Set when instant was declined on a close match (ADR-5): the name the
    -- receiving bank has on file, shown to the merchant.
    payee_name_on_file  TEXT,
    -- Set when an instant payout goes out on EFT instead, so the merchant is
    -- told why (e.g. bank_not_on_rtr, rtr_rail_availability, rtr_attempt_dead).
    fallback_reason     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE (merchant_id, idempotency_key)
);

-- One try on one rail. Owns the end-to-end ID.
CREATE TABLE IF NOT EXISTS rail_attempt (
    id              TEXT PRIMARY KEY,
    payout_id       TEXT NOT NULL REFERENCES payout (id),
    rail            TEXT NOT NULL CHECK (rail IN ('rtr', 'eft')),
    direction       TEXT NOT NULL DEFAULT 'outbound' CHECK (direction IN ('outbound')),
    end_to_end_id   TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL,
    reject_class    TEXT CHECK (reject_class IN ('account', 'fraud', 'rail_availability', 'message')),
    reason_code     TEXT,
    -- Status inquiry (ADR-3). timed_out_at is when we recorded the timeout,
    -- always at or after the send, so the finality window counted from it
    -- never closes early. inquiries_counted counts against the budget.
    timed_out_at       TEXT,
    next_inquiry_at    TEXT,
    inquiries_counted  INTEGER NOT NULL DEFAULT 0,
    -- Set on `accepted`: the latest the rail promises to settle it (RTR: at
    -- once; EFT: end of the last settlement business day). Reconciliation's
    -- guardrail starts here.
    settles_by         TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rail_attempt_inquiry_due ON rail_attempt (status, next_inquiry_at);

-- At most one live attempt per payout, enforced by the database.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_attempt_per_payout ON rail_attempt (payout_id)
    WHERE status IN ('submitted', 'timed_out', 'inquiry');

-- Every status change, for both state machines. Append-only.
CREATE TABLE IF NOT EXISTS state_event (
    id           INTEGER PRIMARY KEY,
    entity       TEXT NOT NULL CHECK (entity IN ('payout', 'rail_attempt')),
    entity_id    TEXT NOT NULL,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    actor        TEXT NOT NULL CHECK (actor IN ('system', 'ops')),
    reason       TEXT,
    at           TEXT NOT NULL
);

-- Why a payout is where it is: one row per check run. Append-only.
CREATE TABLE IF NOT EXISTS check_result (
    id               INTEGER PRIMARY KEY,
    payout_id        TEXT NOT NULL REFERENCES payout (id),
    rail_attempt_id  TEXT REFERENCES rail_attempt (id),
    layer            TEXT NOT NULL CHECK (layer IN ('platform', 'rail', 'receiver')),
    check_name       TEXT NOT NULL,
    outcome          TEXT NOT NULL CHECK (outcome IN ('pass', 'warn', 'fail')),
    reason_code      TEXT,
    at               TEXT NOT NULL
);

-- Same key + same payload → same response; same key + different payload → 409.
CREATE TABLE IF NOT EXISTS idempotency_record (
    merchant_id      TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,
    request_hash     TEXT NOT NULL,
    status_code      INTEGER NOT NULL,
    response_json    TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (merchant_id, idempotency_key)
);

-- Work for the worker, written in the same transaction as the change that
-- needs it. The worker picks up items whose due_at has passed.
CREATE TABLE IF NOT EXISTS outbox (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('send_payout')),
    payout_id   TEXT NOT NULL REFERENCES payout (id),
    -- NULL: choose the rail when sending (instant). 'eft': standard or fallback.
    rail        TEXT CHECK (rail IN ('rtr', 'eft')),
    due_at      TEXT NOT NULL,
    done_at     TEXT
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (done_at, due_at);

-- Ops cases: signals a human must look at. A work queue: cleared_at and
-- cleared_reason are set when ops closes it. Opening one never moves money.
-- An open `fraud_reject` case blocks instant payouts for its merchant; the
-- block is derived from the case, so clearing the case lifts it.
CREATE TABLE IF NOT EXISTS ops_case (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN ('payee_no_match_new_account',
                     'engineering_alert', 'fraud_reject')),
    merchant_id  TEXT NOT NULL REFERENCES merchant (id),
    payout_id    TEXT REFERENCES payout (id),
    detail       TEXT,
    opened_at       TEXT NOT NULL,
    cleared_at      TEXT,
    cleared_reason  TEXT,
    CHECK ((cleared_at IS NULL) = (cleared_reason IS NULL))
);

-- Reconciliation breaks: anything the three-way match (payout records ↔
-- ledger ↔ rail settlement report) couldn't line up. A work queue with an
-- age, not a log: resolved_at is set when it is fixed. Reconciliation never
-- moves money; a fix that needs money moved is a new ledger entry by ops.
CREATE TABLE IF NOT EXISTS recon_break (
    id             INTEGER PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('missing_at_rail', 'unknown_to_ledger',
                       'amount_mismatch', 'duplicate', 'stuck')),
    rail           TEXT NOT NULL,
    end_to_end_id  TEXT,
    payout_id      TEXT REFERENCES payout (id),
    detail         TEXT,
    detected_at    TEXT NOT NULL,
    resolved_at    TEXT
);
-- Re-running reconciliation must not open the same break twice.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_break ON recon_break
    (kind, rail, COALESCE(end_to_end_id, ''), COALESCE(payout_id, ''))
    WHERE resolved_at IS NULL;

CREATE TRIGGER IF NOT EXISTS state_event_no_update BEFORE UPDATE ON state_event
BEGIN SELECT RAISE(ABORT, 'state_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS state_event_no_delete BEFORE DELETE ON state_event
BEGIN SELECT RAISE(ABORT, 'state_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS check_result_no_update BEFORE UPDATE ON check_result
BEGIN SELECT RAISE(ABORT, 'check_result is append-only'); END;
CREATE TRIGGER IF NOT EXISTS check_result_no_delete BEFORE DELETE ON check_result
BEGIN SELECT RAISE(ABORT, 'check_result is append-only'); END;
