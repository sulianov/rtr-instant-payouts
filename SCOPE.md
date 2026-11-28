# Instant Payouts on Canada's Real-Time Rail — Project Scope

**Author:** Viacheslav Ulianov
**Version:** 1.1, November 23, 2026 (v1.0 → 1.1: company-neutral, thin end-to-end path first, early ADR drafts, reconciliation guardrail scoped by rail)
**For:** Sr. Staff Technical Program Manager – Payments applications. Company-specific tailoring lives in `targets/`, which stays on disk and out of git.
**Status:** Scoped. Build starts November 24.

---

## 1. Summary

Canada's Real-Time Rail (RTR) went live on November 9, 2026. It runs 24/7/365, its payments are irrevocable, and every message is ISO 20022. Commerce platforms in Canada still commonly pay merchants on business days only, and the bank's processing time comes on top of that.

The project has two halves that tell one story:

- **A working sandbox** of instant merchant payouts over a mock RTR: a ledger, a payout orchestrator, a rail emulator that can inject failures, reconciliation, and an ops dashboard. It proves I understand how payouts break.
- **A program pack** for taking it from pilot to general availability (GA) across Payments, Risk, Treasury, Finance, Legal and Support, written in five product phases (Proposal → Prototype → Build → Release → Results). It proves I can run the program at Sr. Staff scope.

## 2. Why this, why now

**The merchant problem**
- A typical platform payout schedule has a multi-day pay period, and payouts don't go out on weekends or public holidays. Banks then take 1–3 business days to post the deposit. (Each target file cites one platform's published schedule.)
- Merchants on platform community forums ask for instant payouts and point to processors that already offer instant or next-day transfers.

**What changed on November 9**
- RTR is live: 24/7/365, irrevocable, ISO 20022.
- Central fraud services are mandatory from day one, including confirmation of payee, a fraud score for each transaction, and a fraud reporting platform.
- Payment service providers (PSPs) can become participants, not only banks. Payments Canada publishes a participation guide for them.
- Coverage is ramping up. Eight institutions were live at launch, none of them Big Six banks. The target is 9 in 10 Canadian bank accounts reachable by Q3 2027.

**Why it makes a strong TPM story**
- It is cross-org by nature: Payments engineering, Risk, Treasury, Finance, Legal & Compliance, Support, and an outside partner.
- It has a hard external dependency, because Payments Canada onboards participants in sequence.
- Its central risk isn't obvious: irrevocable, push-only money meets refunds and chargebacks that show up days later.
- It builds directly on my previous bank payments work (wire payments and real-time transfer notifications on Kafka).

**Honesty line for the README:** Built from public information only. I don't know {company}'s internal roadmap. If something like this already exists inside {company}, the program pack shows how I'd run it.

## 3. What the project has to prove

| A Sr. Staff payments TPM role asks for | Where the project shows it |
|---|---|
| Understanding of technical architecture and feasibility | Ledger, payout state machine, RTR emulator, reconciliation |
| Large cross-org programs, founder's mindset | Spotted a brand-new opportunity, scoped it, built it, planned the launch |
| Negotiating interdependent priorities | Architecture decision records (ADRs) that show what each team wants, and a real trade-off in the exec update |
| Clear writing for every level | PR/FAQ, one-page exec update, 3-minute Loom |
| Program tools and cadences | Phase gates, risk register, decision log, weekly review format |
| Deep use of AI tools | CLAUDE.md, BUILD_LOG.md, one component built in Pi, AI-drafted weekly update (stretch) |

## 4. Half A — the working system

### 4.1 Components (MVP)

**1. Merchant ledger**
- Double-entry and append-only. Balances (pending, available) are calculated from the entries. They are never stored as the source of truth.
- Entry types: sale, refund, chargeback, fee, financing remittance, payout, payout reversal, write-off, recovery.
- Amount eligible for instant payout = available − risk holdback. The holdback is an instant-only cushion, calculated on read from the entries and never posted; standard payouts are unaffected (ADR-2). Payouts in flight are already out of `available`, because the ledger holds them in `payouts_in_transit` (§12).

**2. Payout orchestrator**
- `POST /payouts` with an `Idempotency-Key`, for `instant` or `standard`.
- Eligibility rules: account tenure, chargeback rate, velocity, per-payout and daily caps, and a cooling-off period after a bank-account change.
- Rail choice, made each time a rail attempt is created: RTR if the receiving institution is reachable and the rail is healthy. Otherwise standard EFT, and the merchant is shown why.
- Confirmation of payee runs once with the platform checks, before funds are held (§12).
- Two linked state machines (§12):
  - Payout: `requested → funds_held → paying → paid → reconciled`, or `paying → released`, or `requested → declined` (terminal, no money moved), or `paying → in_review` (can't prove what happened; only ops moves it out to `paid`, `paying` or `released`).
  - Rail attempt: `submitted → accepted | rejected | timed_out`, and `timed_out → inquiry → accepted | rejected | not_found`.
- Exactly-once effect: one idempotency key never moves money twice, even through retries, timeouts and duplicate responses.

**3. RTR emulator**
- A mock exchange that speaks simplified ISO 20022 XML. It accepts `pacs.008` (credit transfer) and `pacs.028` (status request), and returns `pacs.002` (status report) and `admi.002` (message reject).
- Mock confirmation of payee: match, close match, no match.
- A reachability table that grows over time (8 institutions at launch, Big Six later), so the coverage risk is visible.
- Fault injection: timeouts, late or duplicate acknowledgements, late settlement after a "not found" (inside the finality window), rejects (closed account, invalid account, name mismatch), and a 20-minute exchange outage.
- Per-scenario dedup and finality settings: `dedupe_e2e` and `finality_window_s` (§12).

**4. Reconciliation**
- Three-way match: ledger ↔ payout records ↔ rail settlement report.
- Break types: missing at the rail, unknown to the ledger, amount mismatch, stuck without a final status, duplicate.
- It fixes what's safe to fix automatically (a stuck payout triggers a `pacs.028` status inquiry) and queues the rest with an age.

**5. Ops dashboard:** one page showing payouts per minute, success rate, p50/p95 time-to-funds, rejects by reason, fallback rate, reconciliation breaks by type and age, and simulated losses.

**6. Scenario runner:** `make scenario NAME=<name>`. Each run writes a short summary of what happened, what the controls caught, and what got through.

| Scenario | What it tests |
|---|---|
| `normal-tuesday` | Baseline |
| `bfcm-peak` | 10× volume over Black Friday / Cyber Monday |
| `rtr-outage-20min` | Fallback and queueing during an exchange outage |
| `ato-wave` | Account takeover: bank account changed, then instant payout attempts |
| `big-six-joins` | Reachability jumps and the fallback rate drops |
| `chargeback-after-payout` | Negative balance after an irrevocable payout |
| `lost-answers` (added Nov 27) | Lost answers, a stuck payment and a lost request on RTR, with the rail not deduplicating; a fraud reject. Scripted faults per account, so the Loom shows the same story every run |

### 4.2 Proof points (the README headline)

- 10,000 randomized retries, timeouts and duplicate responses → zero double payouts, and the ledger balances after every run.
- `bfcm-peak` → p95 time-to-funds and the reconciliation break rate stay within target.
- `rtr-outage-20min` → every payout lands on RTR, falls back to EFT, or waits safely in a queue. Nothing is lost and nothing is sent twice.

This is where the QA background shows: the headline is the invariant and chaos tests, not the UI.

### 4.3 Stack

- Python 3.12 via `uv` (it installs Python for you), FastAPI, SQLite, `lxml` for the XML messages, and `pytest` + Hypothesis for invariant tests.
- Background work runs through an outbox table and a worker. Kafka or Redpanda is a stretch goal, not part of the MVP.
- Dashboard: one HTML page served by FastAPI, using Chart.js. No separate frontend build.
- `make demo` runs everything locally in under 2 minutes.
- **Hosted demo on Fly.io** (MVP, not stretch), so a reviewer clicks a link instead of cloning the repo:
  - The same app as local, with seeded merchants and payouts and a button to run each scenario.
  - SQLite is reseeded every time the app starts, so the demo always resets to a clean state.
  - Scenario runs are capped and rate-limited, so the public link can't be abused. No real data, no secrets.
- Build mainly with Claude Code. Build one component in Pi (the scenario runner is a good fit) and write up the comparison in the build log.

### 4.4 Out of scope

- Real money, real bank connections, real RTR access.
- Account-level reserves (funds held back from all payouts for risky merchants). That's an existing platform tool, separate from the instant holdback.
- USD payouts. RTR is a domestic rail, so USD stays on the existing rails.
- Card-push payouts (Visa Direct, Mastercard Send). They appear only as an option in ADR-1.
- Fraud machine learning. Rules only.
- Merchant-facing UI beyond one mock "Pay out now" screen (stretch).
- Request to Pay and other RTR services.
- Incoming RTR payments (the platform as the receiving participant). Sales, refunds and chargebacks arrive on card rails and are simulated as ledger entries. `rail_attempt.direction` keeps the door open.

## 5. Half B — the program pack (`program/`)

Written as if I were the TPM on this at a commerce platform, using five product phases: Proposal → Prototype → Build → Release → Results. Each doc is two pages at most, and the exec update is one page. All five stay neutral and reusable. A company-specific PR/FAQ, if needed, lives in `targets/<company>-prfaq.md`, outside git.

| File | Contents |
|---|---|
| `01-prfaq.md` | Press release for GA day, plus FAQs for merchants, internal teams and execs (neutral; a tailored copy can live in `targets/`) |
| `02-program-plan.md` | Goals and non-goals, metrics and targets, phases with exit gates, dependency map and critical path, RACI, operating cadence |
| `03-adrs.md` | Five decisions, each with options, trade-offs and what each team wants |
| `04-risk-register.md` | Top 10 risks with likelihood, impact, owner, mitigation and early-warning trigger |
| `05-exec-update-week6.md` | Sample week-6 update: status, one real trade-off to decide (holdback level: Risk vs Product), top risks, asks |

**The five ADRs**
1. **RTR access:** become a direct PSP participant, go through a participant bank or connectivity provider, or use card-push as a bridge.
2. **Funding risk:** the holdback model, meaning who absorbs a chargeback that arrives after an irrevocable payout. *Rough draft before the ledger is built.*
3. **Exactly-once effect** across timeouts, given that payments are irrevocable. *Rough draft before the orchestrator is built.*
4. **Fallback** when the receiving bank isn't on RTR or the rail is down.
5. **Confirmation-of-payee mismatch:** block, warn, or hold.

ADR-2 and ADR-3 shape the code, so they are written first as one-paragraph drafts (decision, options, why), the code is built to them, and they are polished with the rest of the pack. That order is part of the story: decide, then build.

### 5.1 Draft phase plan

| Phase | What happens | Exit gate |
|---|---|---|
| Proposal | Problem, sizing, access-model decision (ADR-1) | Execs sign off on the access model and v1 scope |
| Prototype | Prototype built mostly with AI (this repo), risk model, pricing hypothesis | Risk and Finance agree on the holdback model |
| Build | Integration, RTR onboarding in Payments Canada's sequence, 24/7 runbooks for Support and finance ops | Onboarding tests passed; ≥95% of reconciliation breaks fixed automatically in test |
| Release | Staff dogfood → beta for tenured, low-risk merchants at reachable banks → GA in Canada as coverage grows | At each step: success ≥99.5%, losses and support contacts under target |
| Results | Adoption, revenue and retention compared with a control group | Go/no-go on making instant the default |

### 5.2 Starting metrics (to calibrate during Proposal)

- **North star:** median time-to-funds for eligible payouts. Target under 30 seconds on RTR, down from days today.
- **Guardrails:**
  - Losses on instant payouts ≤2 bps of volume
  - First-attempt success ≥99%, and final success including fallback ≥99.9%
  - Reconciliation, by rail: 100% of RTR payouts reconciled within 1 hour; 100% of EFT payouts reconciled by end of the business day their settlement file arrives
  - ≤3 support contacts per 1,000 instant payouts
- **Adoption and business:** share of eligible merchants using instant at least once in 30 days, instant-payout fee revenue, and churn to other processors in the beta group.

### 5.3 The risks that make this Sr. Staff work

Lead with these in interviews:
1. **Irrevocable money vs. late refunds and chargebacks.** Once an RTR payout lands, it can't be recalled. A refund or chargeback that arrives later leaves a negative balance that has to be collected some other way. Instant payouts turn that into credit exposure, so the program needs holdbacks, tenure rules and caps.
2. **Account takeover.** An attacker changes the payout bank account and then requests an instant payout. Controls: a cooling-off period, confirmation of payee, and step-up authentication.
3. **24/7 money, business-hours teams.** Treasury has to fund weekend and holiday payouts. Finance and Support need weekend coverage for reconciliation and incidents.
4. **Coverage ramp.** The Big Six banks weren't on RTR at launch, so few accounts are reachable early on, and the fallback experience has to be clear and honest.
5. **Partner dependency.** If access goes through a participant bank, that bank's onboarding slot and roadmap sit on the critical path.
6. **Merchant financing.** If the platform offers merchant cash advances repaid by a daily remittance from sales, instant payouts must not starve that remittance.

## 6. Timeline (about 30 hours)

Thin end-to-end path first, then depth. By Friday one instant payout runs through every component, even if each is crude. After that, each session deepens one component, so a slow ledger can't squeeze out the dashboard and the hosted demo.

| When | Work | Output |
|---|---|---|
| Tue, Nov 24 (evening) | Decide the open design questions (§12). Rough drafts of ADR-2 and ADR-3. Repo setup: `uv`, Makefile, pytest, simulated clock | Decisions logged; `make test` runs |
| Wed–Fri, Nov 25–27 (evenings) | Thin end-to-end path: minimal ledger → orchestrator → RTR emulator (happy path) → reconciliation match → bare dashboard page | `make demo` runs one instant payout end to end; first invariant test |
| Sat–Sun, Nov 28–29 | Depth: full ledger entry types and Hypothesis invariants; full state machine, idempotency and eligibility; emulator fault injection | 10,000-run invariant test passing |
| Mon–Fri, Nov 30–Dec 4 (evenings) | First Fly.io deploy early in the week (with OK). Reconciliation breaks and auto-resolution, dashboard charts, scenario runner (Pi), README | Live demo link, all 6 scenarios, screenshots and proof points |
| Sat–Sun, Dec 5–6 | Program pack: polish ADR-2 and ADR-3, write the rest | `program/` complete |
| Mon–Fri, Dec 7–11 | 3-minute Loom, outreach, submit | Application in by Fri, Dec 11 |

Outreach waits until the week of Dec 7. By then BFCM (Nov 27–30), the busiest stretch of the year for commerce payments teams, is over and the demo exists.

## 7. Definition of done

- [ ] `make demo` runs on a clean machine in under 2 minutes
- [ ] Hosted demo is live on Fly.io, resets to a clean state on restart, and every scenario runs from its page
- [ ] Invariant tests pass: zero double payouts, and the ledger always balances
- [ ] All 6 scenarios run and write a summary
- [ ] README readable in 90 seconds: problem, demo GIF, proof points, links to the hosted demo, the program pack and the Loom
- [ ] Program pack: 5 docs, each two pages at most
- [ ] Loom: 3 minutes or less
- [ ] BUILD_LOG.md shows how AI was used, including where it was wrong

## 8. Loom outline (3 minutes)

- **0:00–0:30** The merchant problem, and what changed on Nov 9.
- **0:30–1:30** Demo: an instant payout lands, a reject falls back to EFT, reconciliation catches a stuck payout, and the BFCM run.
- **1:30–2:30** The program: phases and gates, the irrevocable-payout vs. chargeback risk, and how the holdback handles it.
- **2:30–3:00** Why me: bank payments integration at my previous employer (wires and real-time transfer notifications on Kafka), QA roots that turned into chaos testing, TPM across four squads.

The Loom is recorded per target company; see `targets/<company>.md`.

## 9. Outreach

The note and who to send it to are per target; see `targets/<company>.md`.

## 10. Ground rules

- **Public information only.** Nothing from current or previous employers: no specs, code, client names or numbers.
- **Don't copy text from Payments Canada's spec documents** into the repo, because some carry a no-reuse notice. Model the messages on the public ISO 20022 standard and link to Payments Canada's pages.
- **Company-neutral by default.** No company logos or branding anywhere in the repo, the UI or the hosted demo. Use neutral names such as "platform" and "merchant". Company names appear only in `targets/` (kept out of git) and the Loom, so the repo and its history stay company-neutral and reusable.
- **The repo goes public on GitHub, with Viacheslav's OK for each push.** Commits use a GitHub noreply address, never a personal email.

## 11. Stretch goals (only after the MVP is done)

- **AI program assistant:** a script that reads scenario results, the risk register and the decision log, then drafts the weekly exec update. I edit the draft, and the build log shows what I changed.
- **Mock "Pay out now" screen** with the fee, the ETA and the confirmation-of-payee name check.
- **Redpanda** in Docker instead of the outbox worker.
- **Match the emulator's API shapes** to the sandbox RTR APIs on Payments Canada's developer portal, if individuals can get access.

## 12. Decisions and open questions

**Decided (Nov 23)**
- Repo: local only for now, no GitHub.
- Demo: hosted on Fly.io, as part of the MVP.
- Build order: thin end-to-end path by Fri, Nov 27, then deepen one component per session.
- ADR-2 (holdback) and ADR-3 (exactly-once) get rough drafts before the code they shape.
- Reconciliation guardrail is set per rail: RTR within 1 hour; EFT by end of the business day its settlement file arrives.
- Company-neutral repo: company tailoring lives only in `targets/` (gitignored) and the Loom. The program pack, including the PR/FAQ, is neutral.
- **Money in flight is held in the ledger (Q1 = a).** When eligibility passes, one entry moves funds from `available` to `payouts_in_transit`, in the same DB transaction as the check. Eligible = available − holdback. Only money movements get entries (hold, pay out, release); status changes such as `timed_out` don't.
- **Payout is separate from how it's executed (Q2).** A rail-agnostic parent record owns the money hold and the `Idempotency-Key`. Each RTR or EFT try is a child record (FK to the parent) that owns its end-to-end ID. Falling back to EFT adds a new child; the ledger hold doesn't move.
- **Simulated clock (Q4)**, injected everywhere from day one.
- **Names and direction (Nov 24, Q1 + Q7).** Parent `payout`, child `rail_attempt`; "entry" means a ledger line only. The project is outgoing-only, but `rail_attempt` has a `direction` column (`outbound` only for now) so incoming RTR can be added later with its own parent (e.g. `receipt`) without reshaping the rail layer. No single direction-neutral parent table: the two lifecycles differ too much, and "payment" already means the buyer's card payment.
- **Build foundations (Nov 25).**
  - **Plain `sqlite3` with hand-written SQL, no ORM.** The key ledger promise (hold funds in the same transaction as the eligibility check) stays visible as one `BEGIN … COMMIT` block. An ORM would hide transaction behaviour behind sessions, which is the part we want to show. Cost: more boilerplate.
  - **The worker runs in deterministic steps.** It's a function `run_once()` that processes everything due at `clock.now()`. Tests advance the simulated clock, call `run_once()` and check state: no threads, no sleeps. The demo and the hosted app call it in a loop. Why: Hypothesis must be able to replay and shrink a failing run to a minimal example, and timing-dependent threads make runs unrepeatable and tests flaky. The design stays realistic, since the outbox and worker are still separate from the API; only the scheduling is controlled.
  - **Amounts are plain `int` named `*_cents`.** No wrapper type. The rule is already strict, and the invariant tests catch drift.
  - **One injectable clock.** `SystemClock` for the hosted demo, `SimClock` for tests and scenarios. Nothing outside `app/clock.py` reads wall-clock time, and a test enforces it. Business days are a separate calendar, added with EFT.
- **Direction for the state machine (Q3):** a timeout happens only after submit (`submitted → timed_out → status_inquiry`). The inquiry result maps back onto the attempt's real status. Retry depends on the error class: "not processed" errors retry with the same end-to-end ID; business rejects never auto-retry on RTR and go to ops review if they need fixing.

**Open (decide Tue, Nov 24, before code)**
2. **Two state machines.** Payout: `requested → funds_held → paying → paid → reconciled`, or `paying → released (funds back)`, or `paying → in_review` (see 3). Rail attempt: `submitted → accepted | rejected | timed_out → inquiry → accepted | rejected | not_found`. **Decided Nov 24: yes, these replace the flat list.** A payout stays in `paying` while its attempts run, and has at most one live attempt. **All sub-items decided Nov 24:**
   - ~~A `declined` state~~ **Decided Nov 24:** `requested → declined` when platform checks fail. Terminal: no money ever moved, unlike `released` (held, then given back). A retry is a new request with a new `Idempotency-Key`; the same key returns the same decline.
   - ~~Name for `checked`~~ **Decided Nov 24: `funds_held`.** It means "passed platform checks and money held in the ledger". The name says what ops and finance care about; passing the checks is implied, since `declined` covers every failure.
   - ~~Check results as their own layer~~ **Decided Nov 24: a separate, append-only `check_result` table.** Checks happen in three places: the platform (eligibility, caps, cooling-off), the rail (message validation, reachability, central fraud score) and the receiving bank (account open, name match). One status can't say which layer failed and why. One row per check run: `payout_id`, `rail_attempt_id` (null for checks run before any attempt: platform checks and confirmation of payee), layer (`platform | rail | receiver`), check name, outcome (`pass | warn | fail`), reason code, time. Passes are recorded too (proof a check ran, audit evidence). `warn` is a real outcome (e.g. confirmation-of-payee "close match"); warns surface to ops, and what a warn does (block, hold, let through) is ADR-5's call. Re-runs add rows, never edit. Status says where the payout is; check results say why. The dashboard's "rejects by reason" and the ops review queue read from it.
   - ~~Where confirmation of payee and rail choice happen~~ **Decided Nov 24.** Confirmation of payee runs once, at platform-check time, before `funds_held`: a name mismatch is an account-takeover signal whatever the rail, and catching it before money is held is cheapest. It's logged as a `receiver`-layer row (the receiving bank gives the verdict) linked to the `payout` only. Rail choice is made each time a `rail_attempt` is created, using fresh reachability and rail health; EFT fallback is simply the next attempt choosing EFT. If a payout requested as instant ends up on EFT, the merchant is told why.
3. ~~ADR-3 principle~~ **Decided Nov 24: safe without rail dedup, and hold for review when unsure.** The orchestrator must never double-pay even if the rail doesn't reject duplicate end-to-end IDs; rail dedup is a second safety layer, not the main one. That gives this rule for "not found":
   - The original could still be in flight → don't resend; wait and ask again (with backoff).
   - Past the rail's finality window → the attempt is dead; release or open a new attempt.
   - No known finality window, or retry budget used up → **hold the funds and route to ops**, never auto-release after a cutoff. A late settlement after an auto-release would pay the merchant twice, and RTR is irrevocable. A held payout delays money; a double payout loses it.
   - **New payout state `in_review`**, meaning "needs a human to decide where the money goes". Chosen over deriving it from `paying` + attempt status: as a real state, the state machine blocks every automatic process (retry worker, sweeper, recon) from moving it, so no worker can forget to check. Ops and the dashboard filter on it directly ("count in review, oldest first").
     - In: `paying → in_review` (attempt `not_found`, and finality window unknown or retry budget used up). Only way in for now; new ways in are added when a real case needs one.
     - Out, by ops action only, each with a reason code: `in_review → paid` (bank confirms it landed), `in_review → paying` (confirmed dead, ops opens a new attempt, e.g. EFT), `in_review → released` (confirmed dead, funds back).
     - No ledger entries on entering: money stays in `payouts_in_transit` (only money movements get entries).
     - Invariant test: no automatic transition ever leaves `in_review`.
   - **Worker crash mid-send (Nov 24):** if the worker crashes after sending a `pacs.008` but before recording the result, the attempt is treated as `timed_out` on restart: status inquiry first, never a blind resend.
4. ~~Emulator settings to prove it~~ **Decided Nov 24.** Per-scenario settings in `scenarios/*.yaml`:
   - `dedupe_e2e: true|false`. With `false`, a second `pacs.008` with the same end-to-end ID settles again, so a wrong resend becomes a real double payout the test can catch.
   - `finality_window_s: <n>|null`. A payment not settled within *n* seconds never settles; `null` means unknown. The emulator must never settle past its own window.
   - A **late-settlement fault**: a payment answered "not found" still settles later, inside the window. This forces the "don't resend, ask again" branch to prove itself.
   - The orchestrator learns the window only through the adapter interface (`app/rails/base.py`, from rail config), never from emulator internals. For real RTR it stays `null` until the RTR dedup and finality dependency is closed, so every unclear case goes to `in_review`.
   - Hypothesis test matrix: dedup off × window known / unknown is the headline (zero double payouts, ledger balances; unknown window ends unclear cases in `in_review`). Dedup on is a sanity check only.
5. ~~Account-level rejects~~ **Decided Nov 24: four reject classes.** A reject (`pacs.002` RJCT, or `admi.002`) proves no money moved, so releasing is safe and `in_review` isn't needed. The rail adapter maps each rail's reject codes to a class; the orchestrator decides by class, never by raw codes.
   - **Account** (closed, invalid, name mismatch at the receiving bank): no fallback, since EFT would fail too. Release, tell the merchant to update their bank account, and mark that account "needs re-verification" (no new payouts to it until it's updated).
   - **Fraud** (central fraud score rejects): no fallback, ever, since EFT would route around a fraud control. Release, open an ops case, and block instant payouts for that merchant until ops clears it. Standard EFT payouts continue (slower, so lower risk).
   - **Rail availability** (receiving bank unreachable, exchange outage, rate limited): fall back to EFT as a new `rail_attempt`, tell the merchant why, and don't charge the instant fee (if fees are modelled).
   - **Message / technical** (`admi.002`, our malformed message, never processed): fall back to EFT and raise an engineering alert. Never auto-retry on RTR with the same broken message.
   - Account and fraud rejects never auto-retry on RTR.
6. ~~Local `git init`~~ **Decided Nov 24: yes, local only, no remote. Updated Nov 27: the repo goes public on GitHub for the application; history was rewritten first to remove employer names and the personal email.** One commit per session, message approved by Viacheslav. `.gitignore` covers `data/`, `.env` and `targets/` from the first commit, because history is permanent: adding `targets/` later is one commit, removing it later means rewriting history. `targets/` has no version history, so keep a backup copy outside the repo.
7. **ADR-2: what the holdback is.** ~~One cushion or two?~~ **Decided Nov 24: one concept, the instant holdback.** Standard payouts already have a hidden cushion: sales not yet paid out on the schedule. Instant payouts remove it, so the holdback puts it back, for instant only. It's calculated on read from the entries (always rebuildable), never posted, and it doesn't change standard payouts. A ledger-posted reserve was rejected because it would shrink every merchant's standard payout, including those who never use instant. The `reserve` entry type and `reserved` balance are dropped from the MVP; account-level reserves move to §4.4 Out of scope. **Formula decided Nov 24: a flat % of recent sales** (option b). Holdback = rate × sales in the last N days, capped at `available`. Starting config: 10% of 30 days (placeholders; the rate is the Risk vs Product knob in the exec update). Chosen over risk tiers because one rule is easy to explain to merchants ("we keep 10% of your last 30 days of sales as a buffer for instant payouts"). The risky tail is handled by the eligibility gates (tenure, chargeback rate), which make a merchant ineligible for instant rather than tiering the rate. Tiers stay a possible Results-phase change if loss data justifies them; the model doesn't change, only the rate becomes per-merchant. **Loss beyond the holdback, decided Nov 24:** the merchant is liable; the platform carries the risk of not collecting. A negative balance is not a ledger error: the entries still balance, and the negative is a receivable (the merchant owes the platform). Recovery order:
   1. New sales net against the negative automatically.
   2. After N days negative (config, e.g. 60), an ops collections case opens (sandbox: no real debit).
   3. If collection fails, ops writes it off: a `write_off` entry moves the negative from the merchant's balance to a per-merchant written-off debt account, and the platform records the credit loss. Merchant status `debt_written_off`, so the debt is remembered.
   4. If the merchant returns, new sales repay the written-off debt first through `recovery` entries, which shrink the loss. **All payouts (instant and standard) stay blocked until the debt is repaid.**
   - An optional `recovery_fee` exists as config, default 0. Whether a fee or interest on the debt is allowed is a policy and legal decision (terms of service, Canadian law), not engineering's: Legal to decide.
   - The dashboard shows the loss rate (write-offs ÷ instant payout volume), the number behind the Risk vs Product holdback trade-off.
8. **ADR-5: what a confirmation-of-payee result does. Decided Nov 26.** The answer depends on the name result and on whether the bank account is **established**: at least one earlier payout to it succeeded and was never disputed (evidence-based, chosen over time-based, which would overlap with cooling-off). `match` → instant allowed. `close_match` or `unavailable` → instant allowed on an established account (the warn surfaces to ops); declined on a new account, with the reason and the name on file shown to the merchant, who can take a standard payout. `no_match` → declined; on a new account it also raises an ops flag. Cooling-off (no instant for a set time after a bank-account change) stays a separate eligibility rule: confirmation of payee checks whose account it is, cooling-off checks when it changed.

9. **EFT: fallback and standard payouts. Decided Nov 26.**
   - **When an EFT payout counts as `paid`:** when the batch file is accepted at the business-day cutoff, because that's when the money is committed. The merchant is told when it should arrive. Reconciliation confirms the settlement 1–3 business days later.
   - **Proven-dead RTR attempts:** a "not found" after the finality window falls back to EFT as a new attempt, like a `rail_availability` reject. It doesn't release the funds: nothing is wrong with the merchant's account, and they asked to be paid.
   - **Standard payouts are built with EFT:** `speed=standard` goes straight to EFT, limited by `available` with no instant holdback.
     - Confirmation of payee still runs. Only `no_match` declines a standard payout, because a name mismatch is a takeover signal whatever the speed. Warns don't block standard payouts, which is how ADR-5's "take a standard payout" works.
   - **EFT returns are deferred:** an item the receiving bank rejects days after `paid`, for example a closed account. They need a path out of `paid` and a state-machine decision. Open below.

10. **Program pack decisions. Decided Nov 27.**
   - **ADR-1, RTR access:** launch through a participant bank or connectivity provider, and review direct PSP participation at the Results gate. Card-push is only a contingency if the sponsor slot slips.
   - **Fee hypothesis:** a percentage of the payout (1% in the PR/FAQ), labelled a hypothesis to validate in beta.
   - **Holdback trade-off in the exec update:** staged by gate. Beta starts at 10%, and steps down to 5% at GA only if losses stay at or under 2 bps.

**Dependency to track (risk register, ADR-3)**
- Confirm RTR's duplicate-detection and finality rules (which ID, what time window) with Payments Canada or the participant bank. Until confirmed, design as if neither exists.

**Open (decide the week of Dec 7)**
- EFT returns (rejected after `paid`): what state the payout moves to, how the money comes back in the ledger, and what the merchant is told.
- How reviewers see the code when you submit. Options: a public repo created at submission time, a zip, or the hosted demo plus a code walkthrough in the Loom.
- ~~Whether `targets/` ships with the repo~~ Decided Nov 24: it stays out of git; the repo is company-neutral.

## Sources

- Payments Canada, Real-Time Rail (now live; 9 in 10 accounts by Q3 2027): https://www.payments.ca/node/158
- Payments Canada, RTR ISO 20022 message specifications (24/7/365, irrevocable; pacs.008, pacs.028, admi.002; sandbox APIs): https://www.payments.ca/node/181
- Payments Canada, RTR testing and launch (onboarding in sequence): https://www.payments.ca/systems-services/payment-systems/real-time-rail-payment-system/testing-and-launch
- Payments Canada, RTR Participation Guide for PSPs: https://www.payments.ca/sites/default/files/RTR_ParticipationGuide_PaymentServiceProviders.pdf
- Wealth Professional, RTR began settling on Nov 9: https://www.wealthprofessional.ca/news/industry-news/payments-canada-launches-national-payment-system-that-settles-in-seconds/393988
- BetaKit, RTR launches without the Big Six banks: https://betakit.com/?p=412003
- Advisor.ca, mandatory fraud services: https://www.advisor.ca/news/payments-canada-launches-long-delayed-instant-payments-system/
- Pi coding agent: https://pi.dev
- Company-specific sources (payout schedules, merchant forums, financing products, product process) are in `targets/<company>.md`.
