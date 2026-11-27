# PR/FAQ — Instant payouts for merchants in Canada

*Working backwards from GA day. Written in the Proposal phase; the GA date, fee and eligibility rules are hypotheses to validate in Prototype and beta.*

---

## Press release

**Merchants in Canada can now get paid in seconds, any day of the week**

*Toronto — GA day.* Merchants on the platform can now move their available balance to their bank account in seconds, 24 hours a day, including weekends and holidays. Instant payouts run on Canada's Real-Time Rail (RTR), which went live on November 9, 2026.

Until now, merchants waited for a multi-day pay period, payouts paused on weekends and holidays, and the bank took another 1–3 business days to post the deposit. A café owner closing out a busy Saturday had to wait until the following week to pay suppliers. With instant payouts, that money is in the bank before closing time.

**How it works.** In the payouts screen, the merchant taps *Pay out now*. The platform checks that the bank account is theirs (confirmation of payee), sends the money over RTR, and confirms within seconds. The fee is a percentage of the payout (hypothesis: 1%, to validate in beta). Standard payouts stay free and unchanged.

**Honest about coverage.** RTR is still reaching more banks; the target is 9 in 10 Canadian bank accounts by Q3 2027. If a merchant's bank isn't on RTR yet, they see that before paying. If RTR can't complete a payout, the platform sends it by standard EFT, tells the merchant when it will arrive, and charges no instant fee.

Instant payouts are available today to eligible merchants whose bank is on RTR, and more merchants become eligible as coverage grows.

---

## FAQ — merchants

**How fast is "instant"?** Most payouts arrive in seconds. The target is a median under 30 seconds.

**What does it cost?** A percentage of the payout amount (the beta tests 1%). Standard payouts stay free.

**Why can't I pay out my whole balance instantly?** A small part of recent sales stays back as a cushion for refunds and chargebacks: 10% of the last 30 days' sales at launch. It applies only to instant payouts; standard payouts are unchanged. Instant payouts can't be reversed, so the cushion protects you and us if a sale is refunded after you're paid.

**My bank isn't supported. What happens?** You'll see that before you pay. You can take a standard payout, and instant turns on automatically when your bank joins RTR.

**I changed my bank account. Why is instant unavailable?** For your first payout to a new bank account, if the bank's name check isn't a clear match, we send a standard payout. Once a payout has landed in that account, instant unlocks. This stops someone who gets into your account from redirecting your money.

**What if something goes wrong mid-payout?** We never send the same payout twice. If we can't confirm it landed, we ask the network, and your funds stay held until we know. If it can't go instantly, it goes by standard EFT, at no instant fee.

## FAQ — internal teams

**Risk: who absorbs a chargeback that arrives after an irrevocable payout?** The merchant is liable, and the platform carries the risk of not collecting. Controls: eligibility rules (tenure, chargeback rate, caps), the instant-only holdback, confirmation of payee, and a cooling-off period after bank changes. The guardrail is losses at or under 2 bps of instant volume (ADR-2).

**Treasury: what changes?** Payouts happen 24/7, so the sponsor settlement account is prefunded for weekends and holidays. Treasury sets the prefunding level from the volume forecast and the beta's weekend profile.

**Finance: how is it reconciled?** Every payout is matched three ways: the ledger, the payout record and the rail's settlement report. RTR payouts reconcile within 1 hour. EFT fallbacks reconcile by the end of the business day their settlement is due. Breaks go to a queue that shows their age.

**Support: what will merchants ask?** "Why is my instant amount lower than my balance?" (the holdback), "Why isn't my bank supported?" (coverage) and "Why did it go by EFT?" (a reason code is on every payout). Runbooks and weekend coverage are a Build-phase exit gate.

**Legal & Compliance: what needs sign-off?** Merchant terms for instant payouts and the fee, the recovery terms for negative balances (including whether any recovery fee is allowed), how participant obligations split with the sponsor bank, and the use of RTR's central fraud services.

## FAQ — executives

**Why now?** RTR went live on November 9, 2026. It's the first 24/7, irrevocable rail in Canada, and processors that already offer faster payouts are competing for our merchants. Being early while coverage ramps builds the habit before instant becomes table stakes.

**How do we get on the rail?** Through a participant bank or connectivity provider first. Direct participation is reviewed at the Results gate (ADR-1).

**What's the biggest risk?** Irrevocable money going out against sales that can still be refunded or charged back. Instant payouts turn that into credit exposure. The holdback, eligibility rules and loss guardrail contain it, and the holdback rate is the main Risk vs Product decision (see the week-6 exec update).

**How do we know it works?** The prototype proves the hard parts under failure: zero double payouts across randomized timeouts, lost answers and late settlements, with the ledger balanced after every run. Each release step has a gate: success ≥99.5%, and losses and support contacts under target.

**What does success look like?** The median time-to-funds drops from days to under 30 seconds. We measure eligible merchants using instant at least once in 30 days, fee revenue, and churn to other processors against a control group, then decide at Results whether to make instant the default.
