# Program plan — Instant payouts on RTR

*Five product phases, each with an exit gate. Durations are planning assumptions to confirm in Proposal; the sponsor bank's onboarding slot can move them.*

## Goals and non-goals

**Goals**
- Eligible merchants in Canada can pay out their available balance in seconds, 24/7.
- No double payouts, and losses on instant payouts at or under 2 bps of volume.
- An honest experience while RTR coverage ramps: merchants see in advance whether their bank is reachable, and anything RTR can't take goes by EFT.

**Non-goals (v1):** USD payouts; card-push payouts; incoming RTR payments; Request to Pay; account-level reserves (an existing platform tool); fraud machine learning (rules only).

## Metrics and targets

| Metric | Target | Why |
|---|---|---|
| **North star:** median time-to-funds, eligible payouts | < 30 s on RTR (from days today) | The merchant promise |
| Losses on instant payouts | ≤ 2 bps of instant volume | Irrevocable money vs late chargebacks |
| First-attempt success / final success with fallback | ≥ 99% / ≥ 99.9% | Reliability across RTR and EFT |
| Reconciliation | RTR: 100% within 1 h. EFT: 100% by end of the business day its settlement is due. | Finance closes on time, 24/7 |
| Support contacts | ≤ 3 per 1,000 instant payouts | The experience is self-explanatory |
| Ops touches, by type (`in_review`, ops case, unfixed reconciliation break, collections case) | ≤ N per 1,000 instant payouts; N set in beta | The cost of a human stepping in; R4 drives it |
| Adoption, revenue, retention | Eligible merchants using instant in 30 days; fee revenue; churn to other processors vs control | Is it worth making the default? |

**Support contacts and ops touches move separately.** A payout can cause a support contact with no ops work ("why is my instant amount lower?", which the holdback explains), or ops work with no contact (a timeout that ends in `in_review` while the merchant waits quietly). The sandbox dashboard already counts open ops cases and `in_review` payouts.

**If losses go over 2 bps:** nothing switches off automatically. The early warning (R1) comes first, then diagnosis, then five pre-agreed levers from narrowest to broadest: block specific merchants, tighten eligibility, raise the holdback, freeze the rollout, kill switch. Risk owns the first three and exec steering the last two (ADR-2).

## Phases and exit gates

| Phase | Weeks (assumed) | What happens | Exit gate |
|---|---|---|---|
| **Proposal** | 1–4 | Problem and sizing, access model (ADR-1), v1 scope, sponsor shortlist | Execs sign off on the access model and v1 scope |
| **Prototype** | 5–8 | Sandbox built mostly with AI (this repo), holdback model (ADR-2), fee hypothesis, sponsor due diligence | Risk and Finance agree on the holdback model; sponsor selected |
| **Build** | 9–20 | Sponsor integration (API adapter, reject-code mapping, certification in the sponsor's sandbox), RTR onboarding in Payments Canada's sequence, eligibility rules, 24/7 runbooks for Support and finance ops, merchant terms | Sponsor certification and RTR onboarding tests passed; ≥ 95% of reconciliation breaks fixed automatically in test; Legal sign-off |
| **Release** | 21–32 | Staff dogfood → beta for tenured, low-risk merchants at reachable banks → GA in Canada as coverage grows | At each step: success ≥ 99.5%, losses, support contacts and ops touches under target |
| **Results** | 33–40 | Adoption, revenue and retention against a control group; revisit ADR-1 (direct participation) | Go/no-go on making instant the default |

## Dependencies and critical path

```
Sponsor selected ──► Sponsor contract ──► Sponsor sandbox ──► Integration ──► RTR onboarding tests ──► Dogfood ──► Beta ──► GA
       │                  │                                         ▲                                    ▲
       │                  └─► Dedup and finality rules (ADR-3) ─────┘                                    │
       └─► Treasury prefunding model ───────────────────────────────────────────────────────────────────┤
Legal: merchant terms, fee, recovery terms ─────────────────────────────────────────────────────────────┤
Support: runbooks, weekend coverage, reason-code macros ────────────────────────────────────────────────┘
```

- **Critical path:** sponsor selection → contract → RTR onboarding tests. Payments Canada onboards participants in sequence, so the sponsor's slot sets the earliest beta date. A slip there moves everything after it.
- **Near-critical:** the duplicate-detection and finality rules (they decide how many timeouts reach a human) and Treasury's 24/7 prefunding.
- **Off the path but gating:** Legal sign-off on terms and the fee, and Support readiness. Both gate beta, not Build.

## RACI

R = responsible, A = accountable, C = consulted, I = informed.

| Workstream | Payments eng | Risk | Treasury | Finance | Legal & Compl. | Support | Product | TPM |
|---|---|---|---|---|---|---|---|---|
| Access model and sponsor (ADR-1) | C | C | C | C | C | I | A | R |
| Orchestrator, ledger, rail adapter | R/A | C | I | C | I | I | C | C |
| Holdback and eligibility (ADR-2) | R | A | I | C | C | I | C | C |
| 24/7 prefunding | I | C | R/A | C | I | I | I | C |
| Reconciliation and close | R | I | C | A | I | I | I | C |
| Merchant terms, fee, recovery | I | C | I | C | R/A | C | C | C |
| Runbooks, weekend coverage | C | C | C | C | I | R/A | I | C |
| Phase gates, risks, exec updates | C | C | C | C | C | C | C | R/A |

## Operating cadence

- **Weekly program review (30 min):** status by workstream, the critical path, top risks, and decisions needed. Output: the decision log and an updated risk register.
- **Biweekly steering (exec sponsors):** one-page update with one decision to make (sample: `05-exec-update-week6.md`).
- **Gate reviews:** at the end of each phase, against the exit criteria above, with written go/no-go.
- **Release phase:** a daily 15-minute stand-up across Payments, Risk, Treasury and Support, and an on-call rota that includes weekends.
- **Decision log:** every decision with its owner, date and options, starting with the ADRs (`03-adrs.md`).
