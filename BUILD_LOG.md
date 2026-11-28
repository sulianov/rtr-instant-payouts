# Build log — rtr-instant-payouts

How this project was built with AI: what each tool did, where it was right, and where I corrected it. Newest entries go on top.

## Entry template

```
### YYYY-MM-DD — <session title>
- Tool: Claude Code / Claude chat
- Built:
- AI got right:
- AI got wrong / I corrected:
- Time:
```

---

### 2026-11-28 — Hosted demo, README cuts, public-repo cleanup

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - Hosted demo on Fly.io: https://rtr-instant-payouts.fly.dev. The dashboard runs any scenario in the repo on a fresh simulated world and shows its step-by-step story; the live view and the payout API (`/docs`) run on the real clock.
  - Guardrails for a public app with no auth: only repo scenarios run, one at a time; POSTs limited per client IP; `/healthz`; one machine that stops when idle, so every start is clean and idle time is free.
  - README: "Deliberate v1 cuts", each with its reason. Per-target notes (interview, Loom, outreach) moved out of SCOPE into `targets/`. The Pi claim dropped.
- **AI got right:**
  - Recommending a simulated clock for the hosted scenarios: on the real clock, a reviewer would wait 5 minutes for a timeout to resolve.
- **AI got wrong / I corrected:**
  - I asked for the README's "Not built yet" list to become deliberate cuts with reasons.
  - I caught that the project claimed a component built in Pi, which never happened.
- **Notes:** the first deploy's IP step failed on Fly's side; a shared IPv4 and an IPv6 were allocated by hand. The page overflowed on phones; fixed with scrolling cards.
- **Time:** _fill in_

### 2026-11-27 — Repo cleanup, README, lost-answers scenario

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - Repo cleanup before going public: employer names reworded in the two tracked files, and git history rewritten with `git filter-repo` so no past version names them; every commit moved to a GitHub noreply address. A backup bundle of the old history stays outside the repo.
  - README: the problem, proof points, quick start, design, the program pack and an honest status list.
  - `make scenario NAME=<name>` and `scenarios/lost-answers.yaml`: a lost answer, a stuck payment and a lost request on RTR with dedup off, plus a fraud reject. The demo prints a timeline of status inquiries for each timeout.
  - `make soak`: 10,000 runs of the invariant test through a Hypothesis profile (`make test` stays at 200). First run: 10,000 passed, 0 failed, 970 inputs discarded as invalid, 3 min 6 s.
  - Scripted faults per account in the emulator (`fault: lost_request | lost_response | late_settlement`), so a scenario tells the same story on every run. Accounts without one keep the same random sequence as before.
- **AI got right:**
  - A trial rewrite on a scratch clone before touching the real history.
  - The README claims 200 property-test runs, the number that actually runs, not SCOPE's 10,000.
- **AI got wrong / I corrected:**
- **Open:** the GitHub push; the Loom; an unknown-window variant of `lost-answers` that ends in `in_review`.
- **Time:** _fill in_

### 2026-11-27 — Gap analysis and the program pack

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - A gap analysis against SCOPE's MVP list and definition of done.
  - The program pack, drafted. Every fact comes from SCOPE's public sources, and the exec update's numbers are marked illustrative.
    - `01-prfaq.md`: the press release, and FAQs for merchants, internal teams and execs
    - `02-program-plan.md`: goals, metrics, phases with gates, the critical path, RACI and cadence
    - ADR-1 (RTR access) and ADR-4 (fallback) in `03-adrs.md`
    - `04-risk-register.md`: 11 risks, each with an owner and an early-warning trigger
    - `05-exec-update-week6.md`: one page, with the holdback decision
  - Added after review:
    - ADR-2: the 2 bps loss guardrail and a pre-agreed breach response (early warning, diagnose, five levers from blocking one merchant to a kill switch, each with an owner)
    - ADR-1: the sponsor's payment system as a component in the path, with the build scope and risks it adds; new risk R11
    - Program plan: an ops-touches metric next to support contacts; sponsor certification in the Build phase and gate
- **Decisions (SCOPE §12 item 10):**
  - ADR-1: a sponsor bank first, direct participation reviewed later.
  - Fee hypothesis: a percentage of the payout.
  - Holdback: staged by gate, 10% in beta and 5% at GA if losses stay at or under 2 bps.
- **AI got right:**
  - The gap analysis found that the previous employers' names are in two tracked files and in git history. That has to be fixed before the repo goes public.
  - It pointed out that the program pack (half of what the project has to prove) was 1 of 5 docs.
- **AI got wrong / I corrected:**
  - I removed the press release's quote: it added no value or clarity.
  - I asked what happens when losses pass 2 bps; the docs had a guardrail but no response to a breach.
  - I pointed out that the sponsor's payment system adds build scope and risk; the docs treated it as transparent.
- **Open:**
  - Polish pass: `03-adrs.md` is about 6 pages for 5 ADRs.
  - Repo cleanup and fresh history before GitHub; the README; a fault scenario and `make scenario` for the Loom; the 10,000-run invariant count.
- **Time:** _fill in_

### 2026-11-27 — Fraud block

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - A `fraud` reject now does three things, on the first answer or after an inquiry:
    - releases the funds
    - opens a `fraud_reject` ops case
    - blocks instant payouts for that merchant while the case is open; standard payouts continue
  - The block is derived from the open case, not stored as a separate flag, so there's one source of truth.
  - Every instant request records an `instant_not_blocked` check row, passes included.
  - Ops action: `POST /ops/cases/{id}/clear` with a required reason. Clearing twice is a 409. Clearing never moves money. No auth in the sandbox; a real one needs an authenticated, audited operator.
  - The dashboard lists open ops cases.
  - 169 tests. A planted bug (the block check switched off) fails two of them.
- **AI got right:**
- **AI got wrong / I corrected:**
- **Open:** "needs re-verification" after an `account` reject; EFT returns; a scenario per fault for the Loom; the GitHub repo; cloud deploy (later).
- **Time:** _fill in_

### 2026-11-26 (later) — EFT fallback and standard payouts

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - A business-day calendar: weekends, holidays from the scenario (a placeholder list, to confirm against Payments Canada's calendar) and a daily cutoff (21:00 UTC, a placeholder).
  - The EFT batch rail behind the same adapter interface:
    - one file per business day, with settlement 1–3 business days later, random per item but repeatable
    - no dedup, so a resend would settle twice
  - Two new adapter methods keep EFT out of the orchestrator: `accepts_at` (when the rail next takes a payment) and `settles_by` (its settlement promise).
  - Orchestrator fallback by reject class:
    - `rail_availability` → EFT
    - `message` → EFT plus an engineering alert
    - proven-dead RTR attempt → EFT
    - bank not on RTR → EFT
    - `account` and `fraud` → release
    The ledger hold doesn't move, and the merchant sees `fallback_reason` and `arrives_by`.
  - Standard payouts: straight to EFT, limited by `available` with no holdback. Only `no_match` declines them.
  - Reconciliation's guardrail now counts from the rail's own promise. RTR gets 1 hour after acceptance; EFT gets the end of its last settlement business day.
  - Demo: m3, declined instant, takes a standard payout. It goes out at the cutoff, arrives by Mon Nov 30, and is reconciled after settlement.
  - The invariant test covers both rails, both speeds, and 8 simulated days.
  - 164 tests.
- **Decisions (SCOPE §12 item 9):**
  - An EFT payout is `paid` when its file is accepted.
  - A proven-dead RTR attempt falls back to EFT; it doesn't release.
  - Standard payouts are built now.
  - EFT returns are deferred and listed as open.
- **AI got right:**
  - The invariant test found a real bug the unit tests missed. A worker that first ran a few minutes after the cutoff rescheduled the EFT item to the next day, every day, so the payout never left. Fixed: an item queued for its window is sent once due, and a late file goes in the bank's next cycle. Regression test added.
  - A planted bug (falling back to EFT before an RTR attempt is proven dead) was caught as one payout settled on both rails.
- **AI got wrong / I corrected:**
- **Open:**
  - The hosted app has no background worker yet, so EFT payouts there wait for a worker run; this belongs in deploy prep.
  - EFT returns.
  - The fraud block, and "needs re-verification" after account rejects.
- **Time:** _fill in_

### 2026-11-26 — ADR-5 (decision and code), status inquiry and the "not found" rule

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:**
  - ADR-5 written up and committed (decision only; the code comes next).
  - Status inquiry on the orchestrator side (ADR-3). After a timeout, the worker asks the rail (`pacs.028`) on a schedule and acts on the answer:
    - found → `paid`
    - rejected → release
    - "not found" after the finality window → the attempt is dead, release
    - anything else → ask again, then `in_review` once the budget is spent
    The payment itself is never resent. The finality window is counted from when the timeout was recorded, which is never earlier than the send, so it can't close early.
  - Emulator: a late-settlement fault (stuck in the network, "not found", then settles inside the window), lost answers to inquiries, and a config check that late settlement fits inside the window.
  - The invariant test gained these faults, a drain phase, "never resent" (one `pacs.008` per end-to-end ID) and "nothing left hanging".
  - ADR-5 in code:
    - The payee result now depends on the bank account's history. "Established" means an earlier payout to it was paid; "never disputed" waits for disputes.
    - A warn on a new account declines instant. A close-match decline shows the merchant the name the bank has on file, which is never shared on a no match.
    - A no match on a new account opens an ops case: a new `ops_case` table and a dashboard tile.
  - 132 tests.
- **Decisions:**
  - Placeholders, to confirm: first inquiry 30 s after the timeout, then every 2 minutes, with a budget of 5 inconclusive inquiries.
  - With a known window, inquiries before it closes don't count against the budget, and one is booked for the moment it closes.
  - A silent rail never releases funds: without a "not found" there's no proof.
- **AI got right:**
  - Checked the new rules by breaking them on purpose. A resend after an inquiry was caught straight away.
  - Releasing on any "not found" (ignoring the window) was *not* caught at first: the random runs rarely produced a late settlement on an account where money could move. Re-weighted the generator and pinned that case as a fixed example; now it fails loudly.
- **AI got wrong / I corrected:**
- **Side effect worth knowing:** the demo's third merchant banks where RTR isn't live yet. The payee check comes back `unavailable`, so instant is now declined up front instead of held and then released. The merchant message should say "your bank isn't on the real-time network yet", not "we couldn't check the name": the receiver check row keeps the bank's code (`AB08`) for that.
- **Open:** reconciliation breaks opened before an inquiry resolves the payout stay open (auto-resolution); EFT fallback; the fraud block; Fly deploy prep.
- **Time:** _fill in_

### 2026-11-25/26 — Thin end-to-end path

- **Tool:** Claude Code (desktop)
- **Built:** the whole thin path, one component per commit, tests passing at each step (112 at the end).
  - Repo setup: `uv`, Makefile, simulated clock with a guard test against wall-clock reads, explicit SQLite transactions.
  - Ledger: append-only (database triggers), balanced posting, the hold in the same transaction as the eligibility check, the ADR-2 holdback calculated on read.
  - Orchestrator: the `Idempotency-Key` API (replay returns the same response, a different payload returns 409), both state machines with compare-and-set, the `check_result` rows, and the outbox worker. The worker commits the attempt before calling the rail; a crash mid-send becomes `timed_out`, never a resend.
  - RTR emulator: simplified ISO 20022 (`pacs.008`/`pacs.028` in, `pacs.002`/`admi.002` out) with a hardened XML parser; an exchange with a participant list that grows over time, account states, confirmation of payee and a settlement record; `dedupe_e2e`, lost-request and lost-response faults; the adapter maps reject codes to the four classes.
  - Reconciliation: three-way match by end-to-end ID (`paid → reconciled`), five break types in a queue, the 1-hour RTR guardrail.
  - `make demo` (three payouts, step by step) and `make dashboard` (one page: tiles, status chart, breaks, recent payouts, a demo button).
  - The first Hypothesis invariant test: random payouts, replays, lost messages and time gaps, with dedup off and the finality window known or unknown, 200 runs. Zero double payouts, the books balance, money is conserved, one payout per key.
- **Decisions:**
  - Bank details, faults and payee-matching rules live in the scenario file. The reject code → class mapping stays in code: it's a safety rule, so it changes through review and a test, not a config edit.
  - Messages follow the public ISO 20022 standard, not Payments Canada's spec text, which carries a no-reuse notice.
  - "Not found" in reply to a `pacs.028` is an emulator convention (`admi.002` with `NOTF`), to confirm against the real spec. It is never read as a reject.
- **AI got right:**
  - Made a confirmation-of-payee network call run before the database write lock is taken.
  - Found a latent ledger bug: platform-account balances always read 0 (`= NULL` never matches in SQL). Fixed, with a regression test.
  - Checked the invariant test by breaking the code on purpose: a blind resend after a timeout made it fail with a double payout, shrunk to a minimal case.
- **AI got wrong / I corrected:**
  - One test expected a rail reject for an unknown account. Confirmation of payee correctly declined it before anything was sent; the test now uses a closed account.
- **Placeholders to decide:** confirmation-of-payee warns (close match, unavailable) let the payout through for now; that's ADR-5's call.
- **Open for Nov 28–29:** status inquiry and the "not found" rule on the orchestrator side, EFT fallback, the fraud block, the full ledger entry types, late-settlement and outage faults, 10,000-run invariants.
- **Time:** _fill in_

### 2026-11-24 — Design decisions, ADR-3 and ADR-2 drafts

- **Tool:** Claude Code (desktop and Remote Control)
- **Built:** all §12 design questions closed in SCOPE.md and CLAUDE.md; `program/03-adrs.md` with rough drafts of ADR-3 and ADR-2 (ADR-1, 4, 5 stubbed); local git repo (no remote) with `targets/` kept out of history. No code yet.
- **Decisions (one at a time):**
  - **State machines:** `checked` became `funds_held`. `declined` is a terminal state with no money moved. A new `in_review` state can only be left by an ops action. I chose a real state over deriving it from `paying` plus the attempt status, so no automatic process can touch it.
  - **Check results:** an append-only `check_result` table with platform, rail and receiver layers, recording pass, warn and fail. The layer records who gave the verdict. Confirmation of payee runs once, before funds are held. Rail choice is made for each attempt.
  - **ADR-3:** safe without rail dedup. When unsure, route to `in_review`, never auto-release. A worker crash mid-send counts as a timeout. Rejects fall into four classes (account, fraud, rail availability, message); fraud never falls back to EFT and blocks instant payouts. The emulator gets `dedupe_e2e`, `finality_window_s` and a late-settlement fault, and the headline tests run with dedup off.
  - **ADR-2:** one concept only, an instant-only holdback calculated on read. The account-level reserve is dropped. The formula is a flat % of recent sales (10% of 30 days, as placeholders), chosen over risk tiers because merchants can understand it. Losses beyond the holdback: net against new sales, then an ops collections case, then `write_off` into a remembered debt, then `recovery` if the merchant returns. `recovery_fee` defaults to 0 and is for Legal to decide.
  - **Repo:** company-neutral, including the PR/FAQ. `targets/` is gitignored.
- **AI got right:**
  - Spotted the clash between "holdback" and the ledger's "reserve".
  - Spotted the fraud-reject trap: falling back to EFT would route around the control.
  - Spotted the worker-crash-mid-send gap.
  - Pointed out that committing `targets/` would make the company name permanent in history.
  - Corrected my belief that a negative balance makes the ledger "off": it's a receivable, and the books still balance.
- **AI got wrong / I corrected:**
  - Claude framed the holdback and reserve as two possible cushions. I asked why we'd need two, and the answer was that we don't: standard payouts already have a cushion from the payout delay.
  - Claude proposed blocking only instant payouts for a merchant with a written-off debt. I extended it to all payouts.
  - Claude first proposed a plain write-off. I added remembering the debt, so it can be recovered if the merchant comes back.
- **Open for Nov 25:** repo setup (`uv`, Makefile, pytest + Hypothesis, simulated clock), then start the thin end-to-end path.
- **Time:** _fill in_

### 2026-11-23 — Plan review (SCOPE v1.1)

- **Tool:** Claude Code (desktop)
- **Built:** SCOPE.md v1.1, CLAUDE.md updates, the first `targets/` file. No code yet.
- **Decisions:**
  - Thin end-to-end path by Fri, Nov 27, then deepen one component per session. The old order (ledger, then emulator, then dashboard) risked squeezing the parts reviewers see.
  - Rough drafts of ADR-2 (holdback) and ADR-3 (exactly-once) before the code they shape: decide, then build.
  - Reconciliation guardrail split by rail. "100% within 1 hour" can't hold for EFT, which settles in 1–3 business days.
  - Company-neutral repo. Company tailoring moved to `targets/`; company-specific terms replaced with neutral ones ("financing remittance", "five product phases").
- **AI got right:** Spotted the EFT reconciliation guardrail that couldn't be met, and the double-count risk in the eligibility formula if in-flight money is also posted to the ledger.
- **Design decisions (evening):** in-flight money held in the ledger; payout separate from rail attempts (my idea: parent record plus child RTR/EFT attempts); simulated clock; timeout only after submit, with inquiry results mapped back to real statuses.
- **AI got wrong / I corrected:** Claude said resending with the same end-to-end ID after "not found" is safe because the emulator deduplicates. I pointed out that this relies on the third party's dedup logic. Corrected principle: the orchestrator must be safe without rail dedup; rail dedup is only a second safety layer. Confirming RTR's real dedup and finality rules is now a tracked dependency.
- **Open for Nov 24:** six questions in SCOPE.md §12 (names, two state machines, ADR-3 principle and hold-and-review default, emulator settings, account-level rejects, local git).
- **Time:** about 1.5 hours

### 2026-11-23 — Scoping

- **Tool:** Claude (chat, on my phone) with web research
- **Built:** SCOPE.md, CLAUDE.md and this log. Checked the current facts: RTR went live on Nov 9, 2026; the RTR message flows (pacs.008, pacs.028, admi.002); a target platform's payout timing in Canada and its product process.
- **Decisions:**
  - Instant payouts on RTR over other payments ideas: the rail is brand new, the program is cross-org by nature, and it builds on my previous real-time payments work.
  - Python + SQLite, so setup takes close to zero effort.
  - Program pack written in five product phases.
  - Code stays local for now, with no GitHub repo. The hosted demo on Fly.io is part of the MVP.
- **AI got wrong / I corrected:**
- **Time:** about 1 hour
