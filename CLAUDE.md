# CLAUDE.md — rtr-instant-payouts

Brief for coding agents (Claude Code, Pi). Read SCOPE.md before starting any work. It is the source of truth for what's in and out of scope.

## What this is

A sandbox of instant merchant payouts over a mock Canadian Real-Time Rail (RTR), plus a program pack in `program/`. Portfolio project by Viacheslav Ulianov for Sr. Staff TPM, Payments applications. The project is company-neutral; per-company tailoring lives in `targets/`, which is gitignored. No real money, and no real bank or RTR connections.

## Working agreement

- Viacheslav builds with AI assistance and reviews the output. Before a big change, explain the design choice in plain words.
- The repo is going public on GitHub. Ask before any `git commit` or `git push`, and never create a GitHub repo, add a remote or push without his OK. Commits use his GitHub noreply address, never a personal email.
- Ask before every `fly deploy`, since deploying publishes to a public URL.
- Build a thin end-to-end path first (one instant payout through every component), then deepen one component per session. Keep sessions small, with tests passing before moving on.
- Don't build past an open question in SCOPE.md §12. Ask instead.
- At the end of each session, add an entry to BUILD_LOG.md using the template in that file.

## Stack

- Python 3.12 managed with `uv`; FastAPI; SQLite at `data/sandbox.db` (gitignored); `lxml` for XML; `pytest` + `hypothesis`.
- Database access: plain `sqlite3` and hand-written SQL, no ORM, so transaction boundaries stay explicit.
- Background work: an outbox table and a worker. No Kafka in the MVP. The worker is a deterministic step function, `run_once()`, which processes everything due at `clock.now()`. Tests drive it directly (advance clock → `run_once()` → assert), with no threads or sleeps; the demo calls it in a loop.
- Time: every component receives a `Clock` (`app/clock.py`). Never call `datetime.now()`, `time.time()` or similar anywhere else; `tests/test_no_wall_clock.py` enforces this. All times are timezone-aware UTC.
- Dashboard: one HTML page served by FastAPI, with Chart.js.
- Make targets: `setup`, `test`, `demo`, `scenario NAME=<name>`, `dashboard`, `deploy`.

## Hosted demo (Fly.io)

- One `Dockerfile` and one `fly.toml`. `make deploy` runs `fly deploy`, and only after Viacheslav says OK.
- SQLite is ephemeral on Fly: the app seeds demo data every time it starts. No volume is needed.
- The dashboard has a button for each scenario. Cap scenario size, allow one run at a time, and rate-limit runs by IP.
- No auth and no real data. Secrets, if there are any later, go in `fly secrets`, never in the repo.
- The hosted app and `make demo` run the same code. The only difference is configuration through environment variables.

## Layout

```
rtr-instant-payouts/
  SCOPE.md  CLAUDE.md  BUILD_LOG.md  README.md  Makefile  pyproject.toml
  app/
    ledger/          double-entry ledger, balances, holdback
    payouts/         API, eligibility rules, state machine, idempotency
    rails/
      base.py        adapter interface the orchestrator talks to
      rtr_emulator/  exchange, ISO 20022 builders/parsers, reachability, faults
      eft_batch/     fallback rail mock
    recon/           three-way match, break queue, auto-resolution
    dashboard/       single-page ops dashboard
  scenarios/         one YAML file per scenario (volume, faults, reachability)
  tests/
  program/           PR/FAQ, program plan, ADRs, risk register, exec update
  targets/           per-company tailoring (role, mapping, outreach, sources); gitignored, never committed
  data/              local SQLite (gitignored)
```

## Money and ledger rules (non-negotiable)

- Amounts are integer cents (`int`), never floats. Currency is CAD only.
- Timestamps are UTC, in ISO 8601 format.
- The ledger is append-only. A correction is a new reversing entry, never an update or a delete.
- The entries of every ledger transaction sum to zero.
- Balances (pending, available) are calculated from entries. Any cached balance must be rebuildable from the entries.
- Amount eligible for instant payout = available − risk holdback. The holdback is instant-only: rate × sales in the last N days (config, starting at 10% and 30 days), capped at `available`, calculated on read from the entries and never posted; it never changes standard payouts. No account-level reserve in the MVP.
- A negative balance is a receivable, not a ledger error. Recovery: net against new sales → ops collections case after N days → ops-only `write_off` into a per-merchant written-off debt account (status `debt_written_off`) → `recovery` entries if the merchant returns. All payouts are blocked while a written-off debt is unpaid. `recovery_fee` is config, default 0 (a Legal decision, not ours). In-flight payouts are held in the ledger (`available → payouts_in_transit`, posted in the same DB transaction as the eligibility check), so don't subtract them again.
- Only money movements get ledger entries (hold, pay out, release). Status changes such as `timed_out` don't.

## Payout rules

- Names: `payout` is the rail-agnostic parent (owns the ledger hold and the `Idempotency-Key`); `rail_attempt` is one try on RTR or EFT (owns the end-to-end ID, has a `direction` column, `outbound` only for now). "Entry" means a ledger line, nothing else. Don't call payouts "payments".

- Every endpoint that moves money requires an `Idempotency-Key`. The same key with the same payload returns the same response. The same key with a different payload returns HTTP 409.
- All state transitions go through one state-machine module, and illegal transitions raise an error.
- Two linked state machines, each with its own legal transitions:
  - Payout: `requested → funds_held → paying → paid → reconciled`, or `paying → released` (funds back), or `requested → declined` (platform checks failed; terminal, no ledger entries), or `paying → in_review` (see below). A retry after a decline is a new request with a new `Idempotency-Key`.
  - Rail attempt: `submitted → accepted | rejected | timed_out`, and `timed_out → inquiry → accepted | rejected | not_found`.
  - A payout stays in `paying` while its attempts run and has at most one live attempt. An accepted attempt moves it to `paid`; a dead attempt leads to a new attempt (EFT fallback) or to `released`.
  - Confirmation of payee runs once, with the platform checks, before `funds_held`. Rail choice (RTR or EFT) is made each time a `rail_attempt` is created.
  - What a payee result does (ADR-5): `match` → allowed. `close_match` or `unavailable` → allowed only if the bank account is established (an earlier payout to it succeeded and was never disputed), otherwise instant is declined with the reason. `no_match` → declined, plus an ops flag on a new account.
  - `in_review` means "needs a human to decide where the money goes". `paying → in_review` when an attempt is `not_found` and the finality window is unknown or the retry budget is used up. Only an ops action (with a reason code) moves it out: to `paid`, `paying` (new attempt) or `released`. No automatic process may transition out of `in_review`, and entering it posts no ledger entries.
  - "Not found" rule (ADR-3): could still be in flight → wait and inquire again, never resend; past the finality window → attempt is dead; unsure → `in_review`. Never auto-release after a cutoff. The orchestrator must be safe even if the rail does not deduplicate end-to-end IDs.
- Every check run writes a row to `check_result` (append-only, like the ledger): layer `platform | rail | receiver`, check name, outcome `pass | warn | fail`, reason code, time. Record passes too. Checks run before any attempt (platform checks, confirmation of payee) link to the `payout` only; checks run during an attempt also link to the `rail_attempt`. The layer records who gave the verdict, not when the check ran. Status says where a payout is; check results say why.
- A timeout is not a failure. RTR payments are irrevocable, so after a timeout, never resend a credit transfer without first sending a status inquiry (`pacs.028`). A worker crash with an unknown send outcome counts as a timeout too (ADR-3).
- Rejects are proof no money moved. The rail adapter maps reject codes to four classes, and the orchestrator acts by class only:
  - `account`: no fallback; release, tell the merchant, mark the bank account "needs re-verification".
  - `fraud`: no fallback, ever; release, open an ops case, block instant payouts for the merchant until ops clears it (standard payouts continue).
  - `rail_availability`: fall back to EFT as a new attempt; tell the merchant why; no instant fee.
  - `message`: fall back to EFT and raise an engineering alert; never resend the same message on RTR.

## Rails

- The orchestrator talks to rails only through the adapter interface in `app/rails/base.py`. It never imports emulator internals, so the emulator can later be swapped for a real sandbox.
- The RTR emulator speaks simplified ISO 20022 XML. It accepts `pacs.008` and `pacs.028`, and returns `pacs.002` and `admi.002`.
- Fault injection is set per scenario in `scenarios/*.yaml`, never hard-coded. This includes `dedupe_e2e` (off means a duplicate `pacs.008` settles again), `finality_window_s` (`null` = unknown; the emulator never settles past it) and a late-settlement fault (settles after a "not found", inside the window).
- The orchestrator gets the finality window only from the adapter interface, never from emulator internals.
- `eft_batch` is the fallback rail. It runs on business days only and settles in 1–3 business days (simulated clock).
- EFT payouts (SCOPE §12 item 9):
  - An EFT attempt is submitted at the next business-day cutoff and is `accepted` (payout `paid`) when the file is accepted. It settles 1–3 business days later, and reconciliation confirms it.
  - `speed=standard` goes straight to EFT, limited by `available` with no holdback. Only `no_match` declines it.
  - A proven-dead RTR attempt falls back to EFT; it never releases.
  - EFT returns are not built yet.

## Testing

- The invariant tests are the headline: under randomized retries, timeouts and duplicate responses, there are zero double payouts and the ledger always balances. Use Hypothesis for them. The headline runs have `dedupe_e2e: false`, with the finality window both known and `null`; dedup-on runs are only a sanity check.
- Every bug fix gets a regression test.
- `make test` must pass before a session ends.

## Ground rules

- Public information only. Nothing from current or previous employers: no specs, code, client names or numbers.
- Don't paste text from Payments Canada's spec documents into the repo. Model the messages on the public ISO 20022 standard and link to payments.ca.
- Company-neutral: no company names, logos or branding in code, UI, the hosted demo or docs. Use neutral names such as "platform" and "merchant". Company names appear only in `targets/` (gitignored) and the Loom. Never put a company name in a tracked file or a commit message, since git history is permanent.
- No secrets in the repo. Anything sensitive goes in `.env`, which is gitignored.

## Out of scope

See SCOPE.md §4.4. If a task drifts outside it, stop and ask.
