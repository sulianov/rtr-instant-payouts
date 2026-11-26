# Architecture decision records

Five decisions for the instant payouts program. ADR-2 and ADR-3 shape the code, so they are drafted first, the code is built to them, and all five are polished with the rest of the program pack.

---

## ADR-1 — RTR access

*Not drafted yet.*

## ADR-2 — Funding risk (holdback model)

**Status:** Rough draft, Nov 24, 2026. The ledger is built to this draft; it gets polished on Dec 5–6.

**Decided so far:** the holdback is one concept, an instant-only cushion. Standard payouts already have a hidden cushion, the sales not yet paid out on the schedule. Instant payouts remove it, so the holdback puts it back, for instant only. It's calculated on read from the ledger entries and never posted, so standard payouts are unchanged. A ledger-posted reserve was rejected: it would shrink every merchant's standard payout, including merchants who never use instant. Account-level reserves for risky merchants are an existing platform tool and out of scope.

**Formula (decided):** holdback = a flat rate × the merchant's sales in the last N days, capped at `available`. Starting config: 10% of 30 days. Placeholders; the rate is the knob Risk and Product negotiate.

| Option | Why not (or why) |
|---|---|
| Flat % of available | Tracks the balance, not the exposure. An old balance with no recent sales carries little chargeback risk but gets held back the most. |
| Risk-tiered % of available | Rewards good merchants, but has the same blind spot. |
| Risk-tiered % of recent sales | Most precise, but harder to explain to merchants, and the eligibility gates already exclude the riskiest accounts. Kept as a possible later change if loss data justifies it. |
| **Flat % of recent sales (chosen)** | Follows the exposure, since chargebacks come from recent sales, and fits in one sentence for merchants. |

**Loss beyond the holdback (decided):** the merchant is liable; the platform carries the risk of not collecting. A negative balance is a receivable, not a ledger error. Recovery order:
1. New sales net against the negative automatically.
2. After N days negative, an ops collections case opens.
3. If collection fails, ops writes the debt off. A `write_off` entry moves it to a per-merchant written-off debt account, the platform books the credit loss, and the merchant is marked `debt_written_off`.
4. If the merchant returns, new sales repay the debt first (`recovery` entries), and all payouts stay blocked until it's repaid.

The loss rate (write-offs ÷ instant payout volume) is the number Risk and Product argue over when setting the holdback rate. Finance uses it to check whether the instant fee covers expected losses.

**Routed elsewhere:** any fee or interest on a recovered debt. It's modelled as `recovery_fee`, default 0. Whether it's allowed is for Legal (terms of service and Canadian law), not engineering.

**What each team wants:**
- **Product:** a low rate, and a rule merchants understand.
- **Risk:** a rate that covers expected chargebacks.
- **Finance:** loss rate below the instant fee margin.
- **Legal:** recovery terms the terms of service actually allow.
- **Ops:** a collections queue with clear ageing.

---

## ADR-3 — Exactly-once effect across timeouts

**Status:** Rough draft, Nov 24, 2026. The code is built to this draft; it gets polished on Dec 5–6.

### Context

RTR payments are irrevocable and settle in seconds. If a credit transfer times out, we don't know whether the money moved. Resending can pay the merchant twice. Giving up can leave their money stuck. The obvious fix, resending with the same end-to-end ID and letting the rail reject the duplicate, depends on duplicate-detection and finality rules we haven't confirmed for RTR.

### Decision

The orchestrator guarantees one payout's effect at most once, **without relying on the rail to deduplicate**. Rail deduplication is a second safety layer, not the main one.
- **Holding funds:** a payout is keyed by its `Idempotency-Key`. Its funds are held in the ledger (`available → payouts_in_transit`) in the same database transaction as the eligibility check.
- **Attempts:** a payout has at most one live rail attempt.
- **Timeouts:** a timeout is never treated as a failure. It is always followed by a status inquiry (`pacs.028`) before anything else happens.
- **"Not found" answers:**
  - If the original could still be in flight, we wait and ask again. We never resend.
  - Past the rail's finality window, the attempt is dead, and we release the funds or open a new attempt.
  - When we can't prove what happened, the payout moves to `in_review`. Only an ops action, with a reason code, can move it out, and no automatic process can. We never auto-release after a cutoff.
- **Rejects** prove no money moved. They're mapped to four classes:
  - `account`: no fallback.
  - `fraud`: no fallback, ever, and instant payouts are blocked for that merchant.
  - `rail_availability`: fall back to EFT.
  - `message`: fall back to EFT and raise an engineering alert.

### Options considered

| Option | Why not (or why) |
|---|---|
| A. Resend with the same end-to-end ID on timeout; rely on rail dedup | Simple, but a third party's unconfirmed behaviour becomes our main safety control. If dedup is missing or its time window is shorter than our retry gap, we double-pay. |
| B. Never act after a timeout; send every timeout to ops | Safe, but every network blip becomes a manual case. Ops load grows with volume, and merchants wait for hours. |
| C. Auto-release after a fixed cutoff (e.g. 24 h) | No ops work, but a payment that settles after the cutoff pays the merchant twice, and an irrevocable payment can only be recovered by asking the merchant to pay it back. |
| **D. Ask before acting; rely on the finality window; route to `in_review` when unsure (chosen)** | Automatic in the common cases (a quick answer, or a confirmed death past the window). Humans see only the cases nobody can prove. |

### What each team wants

- **Product:** fast payouts and few manual holds. D keeps holds to the cases nobody can prove.
- **Risk and Finance:** zero double payouts on an irrevocable rail. D accepts a delay over a loss.
- **Ops:** a small queue, with a clear reason on each case. Ops gets `in_review` with check results and an age-of-hold view on the dashboard.
- **Engineering:** a design that can be tested and doesn't depend on one rail. The adapter maps reject codes to classes and exposes the finality window. The orchestrator never reads emulator internals.

### Consequences

- An extra payout state, `in_review`, and an ops workflow to resolve it.
- A held payout ties up merchant funds until ops acts, so the age of each hold needs an alert threshold.
- With RTR's finality window unknown (`null`) until the dependency below is confirmed, every unclear case goes to a human. Once the window is confirmed, most of those cases become automatic.
- The emulator needs a `dedupe_e2e` setting, a `finality_window_s` setting and a late-settlement fault. The emulator must never settle past its own window.

### Proof

The Hypothesis invariant tests run with `dedupe_e2e: false`, once with a known finality window and once with an unknown one. Under randomized timeouts, duplicate responses and late settlements, they must show zero double payouts and a balanced ledger, and no automatic transition out of `in_review`. Runs with dedup on are only a sanity check.

### Dependency

Confirm RTR's duplicate-detection and finality rules (which ID, what time window) with Payments Canada or the participant bank. This is tracked in the risk register. Until it's confirmed, design as if neither exists.

### Worker crash mid-send

The worker sends each `pacs.008` from the outbox. If it crashes after sending but before recording the result, it can't know whether the message went out. On restart, an attempt whose send outcome is unknown is treated exactly like a timeout: it moves to `timed_out`, gets a status inquiry, and is never resent blind. *Decided Nov 24.*

---

## ADR-4 — Fallback when RTR is unavailable

*Not drafted yet. The reject classes in ADR-3 feed into it.*

## ADR-5 — Confirmation-of-payee mismatch

**Status:** Rough draft, Nov 26, 2026. Decided and built the same day. "Never disputed" joins the established check once disputes exist; until then, established means an earlier payout to the account was paid.

**Context:** the threat is account takeover. An attacker gets into a merchant's account, swaps in their own bank account and takes an instant payout before anyone notices. RTR is irrevocable, so the money is gone. Confirmation of payee asks the receiving bank whether the name on the account matches the merchant. It runs once, with the platform checks, before funds are held. Its answer is `match`, `close_match`, `no_match` or `unavailable`.

**The insight:** a name mismatch on a bank account the merchant has been paid to for months is almost always noise ("Inc" vs "Incorporated"). The same mismatch on a bank account added yesterday is the attack pattern. So the decision depends on the name result *and* on how established the bank account is.

**Decision:**

| Payee check | Established bank account | New bank account |
|---|---|---|
| `match` | Instant allowed | Instant allowed (cooling-off still applies) |
| `close_match` | Instant allowed; the `warn` row surfaces to ops | Instant declined; the merchant sees why and the name the bank has on file, and can take a standard payout |
| `unavailable` | Same as `close_match`: no answer is no evidence | Same as `close_match` |
| `no_match` | Declined | Declined, plus an ops flag (strongest takeover signal) |

**"Established" is evidence-based:** at least one earlier payout to this bank account succeeded and was never disputed. The real merchant has been paid there and would have complained if the account weren't theirs. In merchant words: "your first payout to a new bank account is standard; instant unlocks after that." Until standard payouts exist, a declined instant payout tells the merchant to retry once standard payouts are available.

**Options considered for a warn (`close_match`, `unavailable`):**

| Option | Why not (or why) |
|---|---|
| Let it through, flag for ops | No friction, but exactly how an attacker with a near-name account gets paid. |
| Always refuse instant | Safe, but honest merchants with "Inc" vs "Incorporated" hit it on every payout: support load and churn. |
| Hold for ops review | Needs 24/7 ops for a 24/7 rail, and defeats "instant". |
| **Risk-based on the bank account's history (chosen)** | Only the first payout to a new account is slowed, which is the moment of highest risk. |

**Options considered for "established":**

| Option | Why not (or why) |
|---|---|
| Time-based (added more than N days ago) | Overlaps with the cooling-off period, so it adds little on its own. |
| **Evidence-based (an earlier successful, undisputed payout) (chosen)** | Doesn't overlap with cooling-off, and is easy to explain to merchants. |

**How it fits with the other account-takeover controls:** cooling-off checks *when* the bank account changed (no instant payouts for a set time after a change, so the real merchant can see the "bank account changed" notice and react). Confirmation of payee checks *whose* account it is. Step-up authentication on the bank change checks *who* made it. Each covers a gap in the others: an attacker who opens an account in the merchant's exact name passes the payee check but is still stopped by cooling-off.

**What each team wants:**
- **Risk:** refuse instant on any doubt.
- **Product:** no friction on payouts.
- **Support:** few confused merchants and a clear reason when instant is refused.
- **Ops:** a queue only for the real takeover signals, not every "Inc" mismatch.

**Proof:** the `ato-wave` scenario (bank account changed, then instant payout attempts) shows the takeover attempts stopped and the false-positive rate on established accounts.
