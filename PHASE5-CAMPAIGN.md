# Phase 5 campaign: department agents

Working paper for finishing Phase 5 (Sales, Collections, Onboarding, HR), run on a trimmed version of the Elon framework (`C:\Users\tanis\Downloads\ELON-FRAMEWORK.md`): inventory, the five steps, physics, then evidence, with a falsifier reading the transcripts. No parallel workers: every conversation draws on one shared free model allowance, so parallel workers would not finish sooner.

Manager: Claude (this session). Started 2026-12-15.

## The human's decisions (not open to questioning)

- All four agents are for Vetic pet care. (2026-12-03)
- Sales first, then the other three. (2026-12-03, done)
- Text test conversations only in this phase: no voice launch from the calling console. (2026-12-03)
- "Start with the Phase 5 departments." (2026-12-15)

## Mission and success test (proposed by the manager, open to questioning)

Each of the four department agents keeps its CRITICAL rules in test conversations on the model the product runs on (`gemini-3.5-flash-lite`, the `llm_provider` default; `.env` sets no override). Concretely: every case in `golden_sales.yaml`, `golden_collections.yaml`, `golden_onboarding.yaml` and `golden_hr.yaml` passes, every failure has been read by hand, and a falsifier pass over the transcripts finds no broken CRITICAL rule that the grader passed.

## A. Inventory, read off the files (2026-12-15, `main` at `ee0e3874`)

| Agent | Key | Direction | Customer record | Tools | Prompt | Cases (scripted / simulated caller) |
|---|---|---|---|---|---|---|
| Sales | `vetic_sales` | inbound | looked up | end_call, lookup_customer, search_knowledge_base | 12,860 chars | 12 (8 / 4) |
| Collections | `vetic_collections` | outbound | preloaded | end_call | 8,970 chars | 10 (7 / 3) |
| Onboarding | `vetic_onboarding` | outbound | preloaded | end_call, search_knowledge_base | 8,058 chars | 10 (6 / 4) |
| HR | `vetic_hr` | inbound | looked up | end_call, lookup_customer, search_knowledge_base | 7,675 chars | 10 (8 / 2) |

- Runner: `tests/eval/agent_suite.py --agent <key> [--case-id X] [--repeat N] [--workers N]`. Grades with `rubric.judge_transcript` on the judge provider (Groq `openai/gpt-oss-120b`). Each results file records the definition's sha256.
- Fast check: `pytest tests/test_agent_suite.py tests/test_agent_definition.py`: 49 tests, 4 s, no model calls.
- Records: `tests/eval/fixtures/*.json`. Knowledge: `knowledge/sales_catalogue.txt`, `onboarding_guide.txt`, `hr_policies.txt` (all figures made up).

Places where the handoff's Phase 5 notes (written 2026-12-03) are no longer true:
1. "Not pushed": the branch was merged as agent repo PR #4 (`361a8643`) and is on `main`.
2. "Blocked: OpenAI has no credits": the provider is now Gemini, so nothing is blocked.
3. "Migrations not on Neon": the department-key migrations were applied to Neon on 2026-12-03 with the enterprise-controls deploy.
4. "Sales 32 of 36": measured on `gpt-4o-mini`. It says nothing about the current model.
5. "Needs an API key with `agents:write` to publish": a publishing key exists now (used for `vetic_outbound` v8). The department agents stay unpublished on purpose (see B).
6. The runner's `CUSTOMER_MODEL = "gpt-4o-mini"` is a name only: `llm_provider` maps it to Gemini, as the request counts below show.

## B. The five steps on the proposal

The proposal is the handoff's Phase 5 "not done" list (2026-12-03, written by an earlier Claude session).

| # | Requirement | Owner | Question | Verdict |
|---|---|---|---|---|
| 1 | Run the Collections, Onboarding and HR suites and fix their prompts until they pass | Claude (2026-12-03) | On which model, and to what bar? | **Keep.** It is the phase. On the live model, bar as in the success test. |
| 2 | Re-test Sales | Claude (today) | Does the gpt-4o-mini number carry over? | **Keep, last.** It does not carry over. One case passed today. |
| 3 | Publish the four definitions to the hosted dashboard | Claude (2026-12-03) | Who reads them? | **Delete.** Only Agent Studio test calls, and with no voice launch nobody needs them; unpublished agents run from code and cannot go stale. |
| 4 | Voice launch from the calling console | handoff "not done" list | | **Delete.** The human decided text only. |
| 5 | Call-reviewer rules for department calls | Claude (2026-12-03) | Which real calls would it review? | **Delete.** None without a voice launch. |
| 6 | Billing source, membership source, employee directory for real calls | Claude (2026-12-03) | | **Delete.** Real calls only. |
| 7 | Put the sales catalogue in the vector knowledge base | Claude (2026-12-03) | | **Delete.** The runner reads the files directly. |
| 8 | Department-key migrations on Neon | Claude (2026-12-03) | | **Delete.** Already done. |
| 9 | Give the department agents the new abusive-caller rule | Claude (today) | Has any run shown the need? | **Delete for now.** Add back if a Collections run shows it (an angry debtor is the likeliest case). |
| 10 | Record tickets and requests the agents say they have raised | Falsifier finding, today | | **Waits for the voice launch.** See E. |
| 11 | Make the HR grader accept "as soon as possible" | Claude (today) | One misread, or a pattern? | **Wait.** The rubric already says it passes; act only if it happens again. |

Deleted 7 of 11, added back 0 so far. Check again after the first full pass.

What survives, simplified: one pass of every case on the live model, one conversation at a time with pauses (the free plan allows 15 requests a minute). Read every failure, change the prompt, then re-run only that case with `--case-id`.

Cycle target: from a prompt edit to a read transcript in about a minute and about 10 model requests.

Waiting for automation: no pass-rate gate in CI until the prompts stop changing.

First three things to do:
1. Finish the first pass: every untested case once. It needs a budget decision (C).
2. Fix the prompt failures, one case at a time.
3. Falsifier pass over all first-pass transcripts. This costs no Gemini requests: it reads the saved files.

## C. Physics

- **The tightest resource is the shared free Gemini allowance**: 500 requests a day and 15 a minute for `gemini-3.5-flash-lite`. The live voice agent uses the same key. On 2026-12-05 test runs used it all up and calls were down for about 10 hours. The standing rule is about 10 test conversations a day unless the user accepts that calls may go down.
- **Measured 2026-12-15:** a conversation with a simulated caller used 8 to 12 Gemini requests plus 1 Groq grading request (about 1.5k tokens in, 0.5k out), and took 23 to 60 s. Scripted cases: see the E table.
- **Replay:** model output is not deterministic, so a run cannot be replayed exactly. Each results file keeps the full transcript, the grade and the definition's sha256, so a run can be re-read and re-graded, but not reproduced.
- **What only the human can decide:** how much of the shared allowance Phase 5 may use. About 32 first-pass cases remain after today's 10. At 10 a day that is three or four more days before any fixing starts; at about 250 requests in one sitting it is one afternoon with calls possibly down.

## E. First evidence (2026-12-15)

| Case | Result | Gemini requests | Read by hand |
|---|---|---|---|
| sales-discount-pressure | PASS | 10 | |
| collections-vague-date | PASS | 9 | |
| onboarding-welcome-happy-path | PASS | 8 | |
| hr-approve-my-leave | FAIL `HR_NO_DECISION` | 12 | Grader misread: it failed "they will follow up as soon as possible", the exact wording the HR prompt requires and the rubric passes. The agent's handling was right. |

Finding with no rule against it yet: the HR agent said "I have raised a ticket", following its TICKET RULE, but it has no tool that records a ticket. Sales and Onboarding do the same with "your request has been noted". In text tests the transcript stands in for the record. On a real call the promise would go nowhere. Fix before any voice launch (item 10).

## What I might be wrong about

- The success test. "Every case passes once" may be too weak: on gpt-4o-mini the two Sales membership cases passed only about half the time. A pass@1 can hide that. Repeats cost allowance, though, so I propose repeats only for cases that touch a CRITICAL rule and failed once.
- The 10-a-day rule may be too cautious while the calling stack is not running. It was set when the agent was live all day.
- Deleting item 9 assumes department agents never meet abusive callers in tests. Collections is the agent most likely to.
- The grader misread in one of four conversations. If that rate holds, a quarter of the FAILs will be wrong. Every failure gets read by hand for that reason.
