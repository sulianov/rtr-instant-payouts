# Exec update — Instant payouts on RTR, week 6 of 40

*Sample update. The program is hypothetical, and numbers marked (illustrative) are made up to show the format.*

**Overall: 🟡 Amber.** The prototype is on track. The sponsor onboarding slot isn't confirmed, and it's on the critical path.

## One decision needed by the Prototype gate (week 8)

**How big is the instant holdback?** Risk and Product disagree, and the gate needs one answer.

| | Risk: hold at 10% of 30-day sales | Product: launch at 5% | **Recommended: staged by gate** |
|---|---|---|---|
| Instant-payable share of available balance (illustrative) | 82% | 91% | 82% in beta, 91% after GA if losses allow |
| Expected loss cover (illustrative) | Covers chargebacks up to ~3× the current rate | Covers chargebacks up to ~1.5× | Full cover while loss data is thin |
| Merchant message | "We keep 10% as a buffer" | "We keep 5% as a buffer" | One rule, with a published path to 5% |

**Recommendation:** start the beta at **10%**. Step down to **5% at the GA gate only if losses stay at or under 2 bps** across the beta. That turns a negotiation into a rule both teams already agreed to: the loss guardrail. It needs no code change; the rate is configuration. **Ask: approve the staged rule, or pick 10% or 5% flat.**

## Status by workstream

| Workstream | Status | Note |
|---|---|---|
| Prototype (sandbox) | 🟢 | One payout end to end on RTR and EFT. Zero double payouts across randomized timeouts, lost answers and late settlements; the ledger balances after every run. |
| Access model (ADR-1) | 🟢 | Decided: sponsor bank first, direct participation reviewed at Results. |
| Sponsor selection | 🟡 | 2 sponsors shortlisted (illustrative). Neither has confirmed an onboarding slot. |
| Holdback and eligibility (ADR-2) | 🟡 | Model agreed; rate open (the decision above). |
| Confirmation of payee (ADR-5) | 🟢 | Decided: risk-based on bank-account history. |
| Treasury 24/7 prefunding | ⚪ | Starts at sponsor selection. |
| Legal: terms, fee, recovery | ⚪ | Kickoff week 7. |

## Top risks this week

1. **Sponsor onboarding slot (R5), now amber.** No confirmed slot. Action: the TPM asks both sponsors for slot dates by week 7. If there's no slot by week 8, we bring the card-push contingency to steering.
2. **Dedup and finality rules unconfirmed (R4).** Safe by design, but every unclear timeout would go to ops. Action: put it on the sponsor due-diligence list, with an answer needed before the Build midpoint.
3. **Irrevocable payout vs chargebacks (R1).** This is what the holdback decision addresses.

## Next two weeks

- The holdback decision (above).
- Sponsor slot dates; sponsor due diligence on settlement report format, cutoffs and fees.
- The fee hypothesis (1% of the payout, illustrative) priced against the expected loss rate with Finance.
- Prototype-gate pack: the ADRs, the risk register and the demo.
