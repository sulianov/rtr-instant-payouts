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
