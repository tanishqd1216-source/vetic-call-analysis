# Vetic Voice Agent Architecture

The Vetic Voice Agent is a real-time, WebRTC-based telephony AI that acts as a customer service representative. It replaces the legacy Twilio `<Gather>` pipeline, solving critical issues related to Speech-To-Text (STT) accuracy, response latency, and conversational turn-taking.

This document outlines the agent's technical architecture, prompt engineering pipeline, and core business logic.

## 1. Technical Pipeline & Stack

The agent utilizes **LiveKit** to handle transport and turn-taking, passing audio streams between specialized AI models in real-time.

- **Transport**: LiveKit (WebRTC) handles low-latency audio streaming.
- **STT (Speech-to-Text)**: **Sarvam** (`saaras:v3`). We use the official `livekit-plugins-sarvam` plugin. Sarvam is optimized for Indian English, fixing the garbled transcripts seen in standard STT models. It includes its own Voice Activity Detection (VAD).
- **LLM (Logic)**: **`gpt-4o-mini` via OpenAI** (`livekit-plugins-openai`) powers the core decision-making and call flow logic based on a highly structured system prompt. Optionally routed through a local **Headroom proxy** (`HEADROOM_PROXY_URL`) that compresses the outgoing prompt before it hits OpenAI to cut token cost; falls back to calling OpenAI directly if unset. In practice OpenAI's automatic prompt caching already handles the bulk of the ~5000-token/turn system prompt for free (turn 2+ of a call sees ~97-99% cache hits), so this is mostly a no-op today.
- **TTS (Text-to-Speech)**: **Sarvam** (`bulbul:v3` / `priya` voice). This maintains the required "Aarya" persona.

There are two agent entrypoints sharing this stack: `agent_outbound.py` (outbound service-recovery — customer record is pre-loaded before the call) and `agent_inbound.py` (inbound support — the caller starts unidentified and is verified via a `lookup_customer` tool call or SIP caller ID before the same resolution flow runs). Each registers with LiveKit under its own `agent_name` (`vetic_outbound` / `vetic_inbound`) for explicit dispatch.

## 2. Prompt Engineering & Call Flow

The core intelligence of the agent lives in `agent_outbound.py`. To prevent the LLM from "monologuing" or hallucinating processes, the prompt acts as a strict state machine divided into four distinct phases:

### Phase 1: Introduction
The agent introduces itself as Aarya and authenticates the user by referencing their specific pet and clinic visit dynamically injected from the database.

### Phase 2: Listening & Empathy
The agent is explicitly instructed to let the customer fully explain their issue without interrupting. It must use active listening cues and validate the customer's frustration.

### Phase 3: Resolution Lookup
The prompt contains a massive `RESOLUTION LOOKUP TABLE` mapping user complaints (e.g., Grooming, OPD, Home Delivery, Billing) to strict, step-by-step `ACTION` blocks. 

### Phase 4: The Strict 5-Step Pattern
To ensure a human-like, interactive conversation, the agent executes resolutions using a mandatory 5-step flow:
1. **Offer Resolution**: State the resolution concisely based on the `ACTION` blocks.
2. **Confirm Agreement**: Ask if the customer accepts the resolution (e.g., *"Is that ok for you?"*). Wait for a reply.
3. **Ask for Time**: If the resolution requires scheduling, ask for a time. **CRITICAL**: The agent will not move forward until the customer provides a specific time.
4. **Confirm**: Confirm the booking/time back to the customer.
5. **Wrap Up**: Ask *"Is that all you were looking for or is there anything I can help you with?"* before utilizing the `end_call` tool to disconnect.

## 3. Core Business Logic & Constraints

The prompt strictly enforces several business rules:
- **Zero-Refund Policy**: The agent is hardcoded to deny all monetary refunds, stating: *"As per Vetic's policy, we do not provide monetary refunds."* The *only* exception is if the customer's pet has passed away.
- **No ETAs**: The agent will never promise a "2-3 hour" turnaround SLA. It will state that teams will resolve the issue "shortly" or "internally."
- **No Callbacks Promised**: The agent will not promise that a team will "follow up with you" (to avoid unmet expectations), but rather that they will "investigate and resolve this."
- **No-Repetition Rule**: If a customer denies a resolution twice, the agent will not loop. It will immediately pivot to a default escalation ticket.

## 4. Data Flow & Variables

### Customer Context (`vetic_db.py`)
When a call starts, the agent queries an internal database (matching the Twilio backend) to pull customer context. 
Fields injected into the prompt include: `owner`, `pet`, `service`, `date`, `clinic`, and `city`.

### Required Environment Variables
| Variable | Notes |
|---|---|
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | From your LiveKit Cloud dashboard |
| `SARVAM_API_KEY` | Powers both STT and TTS |
| `OPENAI_API_KEY` | Powers the LLM (`gpt-4o-mini`, hardcoded — no model-selection env var) |
| `HEADROOM_PROXY_URL` | Optional — routes LLM calls through a local Headroom proxy for prompt compression |
| `MERIDIAN_API_URL`, `MERIDIAN_API_KEY` | Optional — the Meridian dashboard backend and this company's API key (see below) |

*(Note: Deepgram is no longer used, as Sarvam handles STT natively).*

### Dashboard connection (`event_reporter.py`, `integrations_loader.py`)
Both agents talk to the [Meridian dashboard](https://github.com/tanishqd1216-source/ai-call-agent-master) backend, authenticated with a per-company API key (`MERIDIAN_API_KEY`, created on the dashboard's Integrations page):

- **Out:** `event_reporter.py` posts `call_started` / `turn` / `phase_change` / `call_ended` events, which become the dashboard's call history.
- **In:** at the start of each call `integrations_loader.py` fetches the CRM/MCP connections an admin enabled for that company and attaches them to the session as MCP servers, so the LLM can call their tools. With no connections configured the session is built exactly as it was before.

Both are best-effort: no key, a rejected key or an unreachable backend is logged once and the call carries on. Note that enabling a connection adds tools to a prompt that has only been evaluated without them, so re-run the eval harness (section 6) before relying on one in production.

## 5. How an agent is defined

An agent is an `AgentDefinition` (`agent_definition.py`): its prompts, greeting and goodbye lines, the tools the LLM gets, the voice, the model and the turn-taking tuning. One runtime, `agent_runtime.py`, runs any definition. `agent_outbound.py` and `agent_inbound.py` now hold only their prompts and their definition.

| File | What it is |
|---|---|
| `agent_definition.py` | The definition format, its validation, and the prompt assemblers. Standard library only. |
| `agent_shared.py` | Runtime pieces and the ten prompt rules every Vetic agent shares word for word. |
| `agent_runtime.py` | The agent class, its tools, and the call entrypoint. |
| `definition_loader.py` | Picks the definition a call runs: the dashboard's published version if there is one, otherwise the built-in one. |
| `agent_outbound.py`, `agent_inbound.py` | `BASE_RULES`, `CALL_FLOW`, and `DEFINITION` for each Vetic agent, plus a worker entrypoint. |
| `agent_sales.py` | The inbound sales agent's `BASE_RULES`, `CALL_FLOW` and `DEFINITION` (key `vetic_sales`). Text and settings only; `agent_worker.py` runs it for a call. |
| `agent_collections.py`, `agent_onboarding.py`, `agent_hr.py` | The same for the outbound collections agent (`vetic_collections`), the outbound member onboarding agent (`vetic_onboarding`) and the inbound HR helpdesk agent (`vetic_hr`). |
| `tests/eval/agent_suite.py` | Test conversations for agents other than the two support agents, played with the agent's own prompt and tools and nothing injected. |
| `agent_worker.py` | One worker for any agent; the dispatcher names the agent in the job metadata. The web console does not use it yet. |
| `tools/sync_agent_definitions.py` | Publishes the built-in definitions to the dashboard. |
| `tools/simulation_runner.py` | Runs the test calls Agent Studio queues for a draft, using the eval harness, and reports the results back. |
| `tools/call_reviewer.py` | Reviews every finished call: summary, sentiment and resolution (gpt-4o-mini), and a grade for each business rule (gpt-5). Categorises inbound calls from what the caller said. |

Two behaviours are switched by the definition rather than written twice:

- `customer_context`: `preloaded` loads the customer record before the call (outbound); `lookup` starts with an unknown caller and fetches the record mid-call (inbound).
- `ops_dashboard`: tracks the call's phase for the live inbound dashboard and reports the end of the call before the goodbye.

**Which definition a call runs.** By default, the one in this repository. If `MERIDIAN_API_KEY` is set and a version has been published on the dashboard for that agent, the call runs the published version; if the dashboard is unreachable or the published version cannot be read, it falls back to the built-in one. Every `call_started` event records the key, source, version and hash of the definition that ran. Set `AGENT_DEFINITIONS=local` to ignore the dashboard.

**Changing a prompt.** Edit `BASE_RULES` / `CALL_FLOW` in the agent file (or a shared rule in `agent_shared.py`), re-run the eval harness, then refresh the snapshot with `python tests/agent_snapshot.py --write`. `tests/test_agent_snapshot.py` fails until you do, on purpose: it pins the exact prompts, tool schemas and speech settings.

**Adding an agent.** Write a definition. If it needs nothing the two existing agents don't do, no runtime code changes. A tool that does not exist yet still has to be written in `agent_runtime.py`.

**Testing a draft from Agent Studio.** The Studio's "Run test calls" button queues a run on the dashboard. `python tools/simulation_runner.py` picks queued runs up, plays the agent's golden set (`tests/eval/golden_*.yaml`) against the draft with `run_eval.py`'s simulator and judge, and reports each case back as it finishes. It needs `MERIDIAN_API_KEY` (with the `simulations:run` scope, which new keys have) and `OPENAI_API_KEY`, and every run spends real model credit. Only agents listed in `SUITES` in that file have a test suite; today that is the two Vetic agents. A run tests the draft's prompt in a text simulation: voice, spoken lines, turn-taking and the draft's own tool list are not exercised.

**The sales agent (`vetic_sales`).** An inbound agent for Vetic's sales line: it answers questions about services, prices and membership, and takes a request for a first visit or a callback. It never takes payment or signs anyone up on a call. Its hard rules come from Vetic's own complaint themes, membership mis-selling and wrong prices quoted on calls: every price or plan it states must come from a knowledge base result in that call, it gives no discount that is not listed, it states a membership's price, cover, validity, exclusions and refund terms before noting interest in it, it accepts "no" the first time, and it hands complaints, refunds and emergencies off instead of selling. A booking request needs the caller's name, number, pet type, area and one specific time, and is confirmed as "noted, the clinic team will confirm", because nothing here writes to a booking system. The prices it sells from are in `knowledge/sales_catalogue.txt`, which is sample data: every figure in it is made up and has to be replaced with the live price list. For a real call the catalogue also has to be added to the knowledge collection (`tools/init_vector_db.py` does not ingest it yet), and the calling console cannot dispatch this agent yet; today it runs in test conversations only.

**Test conversations for the sales agent.** `python tests/eval/agent_suite.py --agent vetic_sales` plays the 12 cases in `tests/eval/golden_sales.yaml` and grades each against the sales rules in `tests/eval/rubric.py` (`SALES_RULES`, kept apart from `RULES` so the call reviewer does not grade support calls against them). Unlike `run_eval.py`, this runner gives the model exactly what the live runtime gives it: the definition's prompt, the definition's tools with the runtime's own descriptions (read from `tests/golden/agent_snapshot.json`), and its model. It injects no guard messages and adds no tools. The knowledge base search is answered from the knowledge files by word overlap rather than by the vector store. Agent Studio's test calls use the same runner for this agent. On the current prompt the suite passes 32 of 36 runs (12 cases, three runs each): the two membership cases pass about half the time, because the model sometimes drops one of the six disclosure items, and the other ten pass every time.

**The collections, onboarding and HR agents.** Three more department agents, each a definition with its own rules, made-up records and test conversations:

- `vetic_collections` (outbound) calls a customer with an overdue payment. It says nothing about the payment until the person confirms who they are, states only what the record shows, never threatens or names a consequence, and leaves with one of three things recorded: a specific payment date, a dispute passed to Finance, or a request for a concession passed to Finance. It has no power to waive or split what is owed, and never takes payment on the call.
- `vetic_onboarding` (outbound) makes the welcome call to a new member. It describes the plan only from the knowledge base, sells nothing unprompted, and takes a request for a first visit. If the member says they did not ask for the membership or wants to cancel, it does not defend the sale: it states the refund terms as written and passes the matter to the billing team.
- `vetic_hr` (inbound) is the employee helpdesk. It reads an employee their own leave and payslip details once it has found their record, answers policy questions only from the HR policy knowledge base, never shares anything about another employee, decides nothing (it raises a ticket), and passes harassment or safety concerns to an HR partner without asking for details.

Their records are JSON files in `tests/eval/fixtures/` (`collections_accounts.json`, `onboarding_members.json`, `hr_employees.json`) and their knowledge is `knowledge/onboarding_guide.txt` and `knowledge/hr_policies.txt`; all of it is sample data, made up for the demo. Their suites are `golden_collections.yaml`, `golden_onboarding.yaml` and `golden_hr.yaml`, ten cases each, run with `python tests/eval/agent_suite.py --agent <key>`. **These three suites have not been run against the model yet**, so the prompts are untuned and no pass rate is known. On a real call these agents would need what the test runner stands in for: a billing source for what a customer owes, a membership source for new members, and an employee directory behind the HR agent's lookup.

**Transcripts and automatic call reviews.** During a call the agent sends each spoken line to the dashboard as a `transcript` event; the dashboard masks phone numbers before storing it. `python tools/call_reviewer.py` reviews each finished call about 20 seconds after it ends and reports the result to the dashboard, where it appears on the call's page and on the Insights page. Each review is two model calls: gpt-4o-mini writes the summary and judges sentiment and whether the issue was resolved, and gpt-5 grades the agent against the rules in `tests/eval/rubric.py`. The rule grading uses gpt-5 because the cheaper models were unreliable at it: on a test call promising a follow-up "within two to three business days", gpt-4o-mini and gpt-5-mini missed the violation every time, while gpt-5 caught it every time without flagging the allowed "as soon as possible". For an inbound call the same gpt-4o-mini step also picks the category of what the caller rang about, from the caller's own words, out of the support taxonomy in `tests/stress_test.md` (the `CATEGORIES` list in the reviewer); the dashboard stores it as the call's category. This is where inbound calls get a category: the agent's prompt tells it to report one during the call with `report_dashboard_state`, but on real calls it never calls that tool. A caller who never says why they are calling leaves the call uncategorised, and a reason that fits nothing in the list is filed under "Other". On the taxonomy's 100 example caller lines the step picks the taxonomy's own category for 85; the rest land in a neighbouring category (app or tech, invoice or membership). A call where the caller never spoke is reviewed without any model. Reviews run after the call, so they add nothing to what the caller waits for. The reviewer needs `MERIDIAN_API_KEY` (with the `calls:review` scope, which new keys have) and `OPENAI_API_KEY`.

## 6. Setup & Execution

### Prerequisites
- Python 3.10+
- A LiveKit Cloud project (https://cloud.livekit.io)

### Local Development Setup
```bat
cd livekit_agent
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Copy the env template and fill in your keys
copy .env.example .env
```

### Running the Agent
```bat
python agent_outbound.py dev   :: outbound (service-recovery)
python agent_inbound.py dev    :: inbound (support)
```
This connects your agent to your LiveKit Cloud project.

### Testing
1. Open the **LiveKit Agents Playground**: https://agents-playground.livekit.io
2. Connect it to your LiveKit Cloud project.
3. Allow microphone access.
4. The agent will greet you. (Use headphones for the best audio experience).

### Running in containers
`Dockerfile` builds one image for all three processes: the calling console (`python webcall_server.py`, the default command) and the two workers (`python agent_inbound.py start`, `python agent_outbound.py start`). The compose file that runs them alongside the dashboard lives in the [dashboard repo](https://github.com/tanishqd1216-source/ai-call-agent-master#running-everything-in-containers):

```bash
docker compose --profile agent up --build -d
```

Three things differ from a local run:

- **The agents run permanently** as their own services, so `AGENTS_MANAGED_EXTERNALLY=true` and the console's start/stop buttons no longer spawn or kill them. Each console asks for its agent explicitly (`/token?agent=inbound|outbound`).
- **The console requires `WEBCALL_SHARED_SECRET`** on every request. It is not published on a host port; the Meridian frontend forwards requests to it after checking the user's login.
- **Shared files live on a volume** mounted at `/data`: the settings file the console edits, the inbound agent's live state, latency logs and recordings (see `runtime_paths.py`).

The customer ticket database is not in the image. Mount it and set `TICKET_DB_PATH`, or set `VETIC_MONGO_URI`; without either, calls run with no customer record.

### Unit tests

`tests/test_agent_definition.py`, `tests/test_agent_runtime.py` and `tests/test_agent_snapshot.py` cover the definition format, the runtime's behaviour around a call (which definition runs, the order of events when a call ends, the identity lookup) and the exact prompts and tool schemas. They need the agent's packages installed but no credentials and no network:

```bash
pytest tests/test_agent_definition.py tests/test_agent_runtime.py tests/test_agent_snapshot.py
```
```bat
pip install pytest
pytest tests/test_meridian_client.py tests/test_runtime_paths.py
```
Covers the dashboard client code and path resolution only (no network, no API keys). CI runs these plus a compile check of every module on each push.

## 7. Evaluation

Correctness and business-rule compliance are graded automatically, not just tested by hand: see
`tests/eval/` — `rubric.py` defines the tagged business rules an LLM judge grades against,
`run_eval.py` runs the golden sets as simulated calls and saves each run under `tests/eval/results/`.
The same rules grade test calls in Agent Studio (`tools/simulation_runner.py`) and every real call
(`tools/call_reviewer.py`), with results shown in the Meridian dashboard. `run_langsmith_eval.py`
is an optional runner that records inbound and outbound runs as LangSmith experiments; it is not
part of the normal flow, and LangSmith call tracing is off unless `LANGSMITH_TRACING` is set. The
reasons are in [`../EVAL_TOOLING_DECISION.md`](../EVAL_TOOLING_DECISION.md).
Real, live-verified numbers and the story of what the eval harness itself got wrong along the way
are in [`../CASE_STUDY.md`](../CASE_STUDY.md).
