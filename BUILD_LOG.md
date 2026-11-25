# Build log — rtr-instant-payouts

How this project was built with AI: what each tool did, where it was right, and where I corrected it. Newest entries go on top.

## Entry template

```
### YYYY-MM-DD — <session title>
- Tool: Claude Code / Pi / Cursor / Claude chat
- Built:
- AI got right:
- AI got wrong / I corrected:
- Time:
```

---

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
  - Instant payouts on RTR over other payments ideas: the rail is brand new, the program is cross-org by nature, and it builds on my earlier real-time payments work.
  - Python + SQLite, so setup takes close to zero effort.
  - Program pack written in five product phases.
  - Code stays local for now, with no GitHub repo. The hosted demo on Fly.io is part of the MVP.
- **AI got wrong / I corrected:**
- **Time:** about 1 hour
