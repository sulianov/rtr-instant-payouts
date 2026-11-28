# Instant merchant payouts on Canada's Real-Time Rail

A working sandbox of instant merchant payouts over a mock Canadian Real-Time Rail (RTR), plus the program pack for taking it from pilot to GA. Portfolio project by Viacheslav Ulianov, built with AI assistance and reviewed line by line.

**Live demo: [rtr-instant-payouts.fly.dev](https://rtr-instant-payouts.fly.dev)**. Click **Run lost-answers** to watch the platform handle lost answers without ever resending. The first visit after a quiet spell takes a few seconds to wake the server.

**The problem.** RTR went live on November 9, 2026: 24/7, irrevocable, ISO 20022. Merchants on commerce platforms still commonly wait for a multi-day pay period, with nothing paid on weekends or holidays, and then another 1–3 business days at the bank. Instant payouts fix that, but irrevocable money creates new ways to lose it: a timeout that tempts a resend, a chargeback after the money has left, a hijacked bank account.

**This repo shows two things:**
- **How payouts break, and how to make them safe** (the sandbox): a double-entry ledger, a payout orchestrator, an RTR emulator that injects failures, an EFT fallback rail, reconciliation and an ops dashboard.
- **How to run the program** (the [program pack](program/)): a PR/FAQ, a phased plan with gates, ADRs, a risk register and a sample exec update, across Payments, Risk, Treasury, Finance, Legal and Support.

## Proof points

- **Zero double payouts under failure, across 10,000 randomized runs.** `make soak` runs the invariant test 10,000 times (last run Nov 27, 2026: 10,000 passed, 0 failed, about 3 minutes), and `make test` runs 200 every time. Each run is a random world with lost requests, lost responses, lost status-inquiry answers, late settlements, and a rail that does *not* deduplicate end-to-end IDs, with the finality window both known and unknown. Every run checks 8 invariants, including: no payout settles twice across RTR and EFT, the ledger balances, money is conserved per merchant, and no message is ever resent.
- **A timeout is not a failure.** After an unclear answer, the orchestrator sends a status inquiry (`pacs.028`) and never resends. If the rail can't say, the payout goes to a human (`in_review`), never to an automatic release.
- **Every bug fix has a regression test.** One real bug was found by the property tests themselves: a worker that ran late rescheduled an EFT file forever.

## Quick start

Needs [uv](https://docs.astral.sh/uv/), which installs Python 3.12 for you.

```bash
make setup
```

```bash
make test
```

```bash
make demo
```

```bash
make scenario NAME=lost-answers
```

```bash
make soak
```

```bash
make dashboard
```

`make demo` runs four payouts on a simulated clock: two instant payouts over RTR, an instant request declined by the confirmation-of-payee rules for a new bank account, and a standard payout that waits for the EFT batch cutoff, settles days later and reconciles. `make scenario NAME=lost-answers` shows the failure cases second by second: an answer lost after the money moved, a payment stuck inside the network, a request that never arrived (paid by EFT once the finality window proves it dead), and a fraud reject that blocks instant for that merchant. `make dashboard` serves the ops dashboard at http://localhost:8000.

## How it works

```mermaid
flowchart LR
    API[Payouts API<br/>Idempotency-Key] --> O[Orchestrator<br/>state machines, checks]
    O --> L[(Ledger<br/>append-only, cents)]
    O --> W[Outbox worker<br/>run_once on a clock]
    W --> A{{Rail adapter interface}}
    A --> RTR[RTR emulator<br/>ISO 20022, fault injection]
    A --> EFT[EFT batch rail<br/>business days only]
    R[Reconciliation<br/>three-way match] --> L
    R --> RTR
    R --> EFT
```

| Hard part | How the sandbox handles it |
|---|---|
| Unclear answer after sending irrevocable money | Status inquiry, never resend. "Not found" inside the finality window means wait; past it, the attempt is dead; unknown window means a human decides. ([ADR-3](program/03-adrs.md)) |
| Rejects | Mapped to four classes, and the orchestrator acts by class: account → release; fraud → release and block instant until ops clears it; rail availability → EFT fallback; message → EFT plus an engineering alert. ([ADR-4](program/03-adrs.md)) |
| Chargebacks after an irrevocable payout | An instant-only holdback (10% of 30-day sales, configurable), computed from ledger entries, never posted, so standard payouts are unchanged. ([ADR-2](program/03-adrs.md)) |
| Account takeover | Confirmation-of-payee results depend on the bank account's history: a weak match on a new account declines instant. ([ADR-5](program/03-adrs.md)) |
| Proving the money adds up | Every payout is matched across the ledger, the payout record and the rail's settlement, with a deadline per rail. |

Design rules: amounts are integer cents; the ledger is append-only and every transaction sums to zero; every state change goes through one state machine; nothing reads the wall clock except `app/clock.py` (a test enforces it), so tests drive time directly with no sleeps.

## Program pack

| Doc | What it is |
|---|---|
| [PR/FAQ](program/01-prfaq.md) | The GA press release, worked backwards, with FAQs for merchants, internal teams and execs |
| [Program plan](program/02-program-plan.md) | Goals, metrics, five phases with exit gates, the critical path, RACI, cadence |
| [ADRs](program/03-adrs.md) | RTR access, the holdback and loss guardrail, exactly-once across timeouts, fallback, confirmation of payee |
| [Risk register](program/04-risk-register.md) | Top risks, each with an owner, a mitigation and an early-warning trigger |
| [Exec update](program/05-exec-update-week6.md) | A one-page week-6 update with one decision to make |

## How it was built

Built with Claude Code over short sessions, one component at a time, with tests passing at the end of each. [BUILD_LOG.md](BUILD_LOG.md) records every session: what the AI built, where it was right, and where I corrected it. [SCOPE.md](SCOPE.md) is the source of truth for scope and the decision log.

**Stack:** Python 3.12 with uv, FastAPI, SQLite with hand-written SQL, lxml, pytest and Hypothesis, Chart.js.

## Status

**Built:** the ledger and holdback; the payout API with idempotency; both state machines; platform checks and confirmation of payee; the RTR emulator with fault injection, status inquiry and late settlement; EFT fallback and standard payouts; the fraud block and ops cases; reconciliation; the dashboard; the property tests.

**Deliberate v1 cuts:**

| Cut | Why |
|---|---|
| Refunds, chargebacks and negative-balance recovery | In v1 the instant-only holdback covers the exposure. The recovery order (netting, collections, write-off) is decided in [ADR-2](program/03-adrs.md) and built in the Build phase. |
| Eligibility rules: tenure, caps, cooling-off | They plug into the check framework that's already built (`check_result`). The values are Risk's call in Proposal, not engineering's. |
| Ops actions out of `in_review` | The sandbox proves the part that matters: nothing leaves `in_review` automatically. The ops screen is a UI on top of the existing state machine. |
| EFT returns | EFT is only the fallback rail here. Returns matter once EFT volume is real; it's an open question in [SCOPE §12](SCOPE.md). |
| Peak, outage, account-takeover and coverage scenarios | `lost-answers` and the 10,000-run soak already cover the failures that can double-pay. The others are load and experience stories for the Release phase. |

## Ground rules

- No real money and no real bank or RTR connections. Everything is simulated.
- Built from public information only. I don't know any platform's internal roadmap; if something like this already exists inside one, the program pack shows how I'd run it.
- The ISO 20022 messages are modelled on the public standard, not copied from Payments Canada's specifications. See [payments.ca](https://www.payments.ca/) for the real RTR.
