# Why call evaluation lives in the dashboard, not in LangSmith

**Decision date:** 2026-12-05
**Status:** in force

## The decision

Call evaluation and call tracing are part of the Meridian dashboard. LangSmith is not used for either. It stays available as an optional engineering tool for golden-set runs, and is switched off.

## What "evaluation" means here

The project evaluates the voice agent in three places. All three grade against the same 16 business rules in `livekit_agent/tests/eval/rubric.py`.

| Layer | When it runs | What it does | Where results go |
|---|---|---|---|
| Golden sets | Before shipping a change | Plays 76 scripted cases across six agents. A model plays the customer, the agent's real prompt and tools reply in text, and a judge model grades each rule PASS / FAIL / N/A. | JSON files in `livekit_agent/tests/eval/results/` |
| Test calls in Agent Studio | Before publishing a draft agent | Runs the same kind of simulated conversation against the draft. | The dashboard, next to the draft |
| Review of every real call | After each call ends | Reads the stored transcript and writes a summary, the caller's sentiment, whether the issue was resolved, and a grade per rule. | The dashboard: call page, Review column, Insights page |

Call tracing is the dashboard's own event log: call start and end, the agent version that ran, phase changes, per-turn latency, and every spoken line.

## The point that settles most of it

The scores are the same either way. The simulated customer, the agent replay and the judge are this project's code and this project's model calls. LangSmith does not run or improve any of them. It records and displays the results. So the choice is about where results live and who can see them, not about how good the evaluation is.

## Comparison

| | In the dashboard (chosen) | LangSmith |
|---|---|---|
| Who sees the results | Each customer company, in its own login, scoped to its own calls | Only whoever holds the LangSmith account |
| Review of real calls | Built in, on every call | Would need the same custom reviewer anyway |
| Insights across calls (sentiment, resolution, rules broken, latency) | Built in | Possible, but in a tool the customer cannot open |
| Testing a draft before publishing | Built into Agent Studio | Not connected to the publish flow |
| Where call content is stored | The product's own database | A third party |
| Phone numbers | Masked before a transcript line is stored | Sent as spoken; masking before export does not exist yet |
| Comparing two eval runs | Manual, by opening result files | Side by side, with changed cases highlighted |
| Repeating a case to rule out sampling noise | Not built in | Built in |
| Seeing inside one turn (prompt, each tool call, timings) | Raw worker log only | Clear timeline per call |
| Agents covered today | All six | Inbound and outbound only |
| Extra cost | None beyond the model calls | The model calls plus the LangSmith plan's limits |
| Extra system to maintain | None | A second runner and datasets kept in step with the first |

## Reasons for the decision

1. **Call review is a product feature.** A company using Meridian needs to see how its own calls went. That has to be inside the product, per company, behind its login. A LangSmith workspace is a developer tool for one team and cannot be handed to a customer.
2. **Customer data stays in one place.** Transcripts contain names and phone numbers. The dashboard masks numbers before storing a line. Traces exported to LangSmith leave the agent before that masking and would carry the content as spoken.
3. **No gain in evaluation quality.** The grades come from the judge model. Moving results to another tool does not change them.
4. **One pipeline covers everything.** The same rules, the same reviewer and the same storage serve golden sets, draft testing and live calls, for all six agents. The LangSmith runner covers two agents and was written before the current agent runtime.
5. **No second dependency.** No extra account, plan limit or outage to manage for something the product already does.

## What this decision costs

These are real gaps, accepted for now.

- **Comparing eval runs is manual.** There is no side-by-side view of two golden-set runs.
- **No repeated trials.** A case that passes or fails by chance looks the same as a real change.
- **No step-by-step trace of a turn.** Debugging a bad reply means reading the raw worker log.
- **All of this is our code to maintain.**

## A weakness neither option fixes

With the model provider set to Gemini, the judge and the agent resolve to the same small model (`gemini-3.5-flash-lite`). Earlier testing in this project showed smaller judges grade the rules unreliably, which is why `gpt-5` was chosen for grading. Current rule grades are therefore less trustworthy than the earlier ones. The fix is a stronger judge model (`GEMINI_STRONG_MODEL`), and it applies equally whichever tool stores the results.

## History

- **September 2026:** eval tracking was moved out of an earlier dashboard page (`/evals`) and into LangSmith. The runner `run_langsmith_eval.py`, two LangSmith datasets and a backfill of earlier results date from then.
- **December 2026:** the product became multi-tenant, and call review, Insights and Agent Studio test calls were built into the dashboard. Golden-set runs since then have used the local runner `run_eval.py`. LangSmith tracing is off on the development machine: the package is not installed and `LANGSMITH_TRACING` is false.

The September move made sense for a single-team project tracking experiments. It stopped fitting once customers needed to see results themselves.

## Where LangSmith could still help

Used privately by the engineering team, on synthetic data only:

- recording golden-set runs as experiments, to compare runs and repeat cases;
- debugging traces from test calls that use the synthetic test customers.

Neither needs customer data, so the privacy objection does not apply. The existing runner would first need testing against the current runtime and extending to the other four agents.

## When to revisit

- A masking step exists before export, so traces could be sent without customer numbers.
- Golden-set comparison or repeated trials become a regular need and building them in-house costs more than adopting LangSmith for that one job.
- A customer asks for evaluation data in an external tool.
