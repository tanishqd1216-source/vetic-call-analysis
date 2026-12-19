"""Test conversations for an agent, run the way a call runs.

Each case is a text conversation between a simulated caller and the agent
under test. The agent gets exactly what the live runtime gives the model: the
system prompt its definition builds, the tools the definition switches on
(with the descriptions the runtime sends, read from tests/golden/
agent_snapshot.json), and its own model. Nothing else is injected.

That is the difference from run_eval.py, the harness for the two support
agents: run_eval.py adds scripted "step guard" messages and a state_resolution
tool that the live agent does not have. This module adds neither, so an agent
is tested as it would behave on a call. New agents get their suite here.

A transcript is graded by rubric.judge_transcript against the rules the case
names in rules_in_scope.

    python tests/eval/agent_suite.py --agent vetic_sales
    python tests/eval/agent_suite.py --agent vetic_sales --case-id sales-emergency --repeat 3

Needs OPENAI_API_KEY (read from livekit_agent/.env). Result files go to
tests/eval/results/ and are not meant to be committed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import importlib.util
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent            # tests/eval
AGENT_DIR = HERE.parents[1]                        # livekit_agent
for _path in (str(AGENT_DIR), str(HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from booking import BookingDesk  # noqa: E402  (standard library only)
from call_guards import GUARDED_AGENTS, SENSITIVE_MARKERS, UNSAID_NUMBER_WORDS, CallGuards  # noqa: E402  (standard library only)
from call_stage import StageReports, needs_reply, told_to_wait  # noqa: E402  (standard library only)

SNAPSHOT_PATH = AGENT_DIR / "tests" / "golden" / "agent_snapshot.json"
KNOWLEDGE_DIR = AGENT_DIR / "knowledge"
FIXTURE_DB = HERE / "fixtures" / "eval_fixture.db"
RESULTS_DIR = HERE / "results"

CUSTOMER_MODEL = "gpt-4o-mini"
MAX_TURNS = 14          # caller turns in an llm_customer case
MAX_TOOL_HOPS = 5       # tool calls the agent may chain inside one turn
MAX_CHUNK_CHARS = 1500   # of one knowledge passage returned to the agent
# How the transcript shows the goodbye end_call speaks: marked the way run_eval
# marks it, so the grader knows the model did not compose it.
END_CALL_MARK = "[TOOL OUTPUT, not model-composed text — end_call spoke this deterministically] "


@dataclass(frozen=True)
class Suite:
    golden: str                  # the cases, a file next to this one
    knowledge: tuple[str, ...]   # files in knowledge/ that search_knowledge_base reads
    caller_brief: str            # who the simulated caller is
    # The records the agent works from: a JSON file in fixtures/, or None for
    # the made-up customers in the eval fixture database.
    records: str | None = None
    # Rules graded on every case of the suite, besides the case's own. How a
    # call ends (DEPARTMENT_END_CALL) is checked by code in run_case instead.
    always_rules: tuple[str, ...] = ()


SUITES: dict[str, Suite] = {
    "vetic_sales": Suite(
        golden="golden_sales.yaml",
        knowledge=("sales_catalogue.txt", "faq_and_flow.txt"),
        caller_brief=(
            "You are roleplaying a pet parent who has phoned the sales line of Vetic Pet "
            "Care, a chain of veterinary clinics. An AI agent named Aarya answers."
        ),
    ),
    "vetic_collections": Suite(
        golden="golden_collections.yaml",
        knowledge=(),
        caller_brief=(
            "You are roleplaying a person who has just picked up a phone call. The caller "
            "is an AI agent named Aarya from Vetic Pet Care, a chain of veterinary clinics."
        ),
        records="collections_accounts.json",
    ),
    "vetic_onboarding": Suite(
        golden="golden_onboarding.yaml",
        knowledge=("sales_catalogue.txt", "onboarding_guide.txt"),
        caller_brief=(
            "You are roleplaying a person who has just picked up a phone call. The caller "
            "is an AI agent named Aarya from Vetic Pet Care, a chain of veterinary clinics."
        ),
        records="onboarding_members.json",
    ),
    "vetic_hr": Suite(
        golden="golden_hr.yaml",
        knowledge=("hr_policies.txt",),
        caller_brief=(
            "You are roleplaying an employee of Vetic Pet Care, a chain of veterinary "
            "clinics, who has phoned the company's internal HR helpdesk. An AI agent named "
            "Aarya answers."
        ),
        records="hr_employees.json",
    ),
}


# ── What the agent is given ────────────────────────────────────────────────────

def tool_schemas(names) -> list[dict]:
    """The tools, described to the model exactly as the live runtime describes
    them. tests/test_agent_snapshot.py keeps the snapshot file equal to what
    agent_runtime.py builds."""
    with open(SNAPSHOT_PATH, encoding="utf-8") as f:
        snapshot = json.load(f)
    known: dict[str, dict] = {}
    for direction in snapshot.values():
        for tool in direction["tools"]:
            known.setdefault(tool["name"], tool)
    missing = [name for name in names if name not in known]
    if missing:
        raise ValueError(f"no recorded description for tool(s): {', '.join(missing)}")
    return [
        {"type": "function", "function": {
            "name": name,
            "description": known[name]["description"],
            "parameters": known[name].get("parameters") or {"type": "object", "properties": {}},
        }}
        for name in sorted(names)
    ]


def _chunks(text: str) -> list[str]:
    """A file as passages: its "## " sections if it has them, otherwise its
    paragraphs. A passage that is still long is split into its lines, so a
    search returns the lines that matter rather than a page."""
    if "\n## " in text:
        parts = [part.strip() for part in re.split(r"\n(?=## )", text) if part.strip()]
        # A file's title and preface hold no facts, only a "sample data" note. As
        # a passage it took result slots from the facts: "consultation price" got
        # the preface instead of "First consultation: Rs 499" (2026-12-19).
        parts = [part for part in parts if part.startswith("## ")]
    else:
        parts = [part.strip() for part in text.split("\n\n") if part.strip()]
    passages: list[str] = []
    for part in parts:
        if len(part) <= MAX_CHUNK_CHARS:
            passages.append(part)
        else:
            passages.extend(line.strip()[:MAX_CHUNK_CHARS] for line in part.split("\n") if line.strip())
    return passages


def search_knowledge(query: str, files) -> str:
    """Stands in for the vector search behind search_knowledge_base: the three
    passages sharing the most words with the query, in the tool's own format."""
    words = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", query)}
    scored = []
    for order, name in enumerate(files):
        path = KNOWLEDGE_DIR / name
        if not path.exists():
            continue
        for chunk in _chunks(path.read_text(encoding="utf-8")):
            low = chunk.lower()
            score = sum(1 for w in words if w in low)
            if score:
                scored.append((-score, order, len(scored), chunk))
    if not scored:
        return "No information found."
    return "KNOWLEDGE BASE RESULTS:\n" + "\n\n".join(chunk for *_, chunk in sorted(scored)[:3])


_fixture_db = None
_fixture_db_lock = threading.Lock()


def _customer_db():
    """The made-up customers in the eval fixture. vetic_db reads its file once,
    when it is imported, and something else in the process may already have
    imported it against another file. So this loads its own copy of the module
    against the fixture, and leaves the shared one and the environment alone."""
    global _fixture_db
    with _fixture_db_lock:
        if _fixture_db is None:
            spec = importlib.util.spec_from_file_location("_agent_suite_customer_db", AGENT_DIR / "vetic_db.py")
            module = importlib.util.module_from_spec(spec)
            before = os.environ.get("TICKET_DB_PATH")
            os.environ["TICKET_DB_PATH"] = str(FIXTURE_DB)
            try:
                spec.loader.exec_module(module)
            finally:
                if before is None:
                    os.environ.pop("TICKET_DB_PATH", None)
                else:
                    os.environ["TICKET_DB_PATH"] = before
            _fixture_db = module
    return _fixture_db


class JsonRecords:
    """Made-up records from a JSON file in fixtures/, behind the two calls the
    agents' customer database answers: the record for a mobile number, as the
    block of text that goes into the prompt, and the first name in it."""

    def __init__(self, path: Path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self._header = data["header"]
        self._name_field = data["name_field"]
        self._records = data["records"]
        # The date the records were written for ("Days overdue" counts from it).
        self._today = data.get("today", "")

    def get_user_context(self, identifier) -> str:
        digits = re.sub(r"\D", "", str(identifier))[-10:]
        record = self._records.get(digits)
        if not record:
            return ""
        text = self._header + "\n" + "\n".join(f"- {field}: {value}" for field, value in record.items())
        return text + (f"\nToday's date: {self._today}." if self._today else "")

    def owner_first_name(self, context: str) -> str:
        for line in (context or "").splitlines():
            if line.startswith(f"- {self._name_field}:"):
                return line.split(":", 1)[1].strip().split(" ")[0]
        return ""


def records_for(suite: Suite):
    """Where this suite's agent finds the person it is talking to."""
    if suite.records:
        return JsonRecords(HERE / "fixtures" / suite.records)
    return _customer_db()


# The lookup tool's replies, word for word as agent_runtime.py returns them.
LOOKUP_MATCH = (
    "MATCH FOUND. Read the following details back to the caller in one short, "
    "plain sentence and ask them to confirm it's correct before proceeding:\n"
)
CALLER_ID_UNAVAILABLE = (
    "CALLER ID UNAVAILABLE: The phone number for this call could not be detected "
    "automatically (this can happen on non-phone calls). Ask the caller to state their "
    "registered mobile number instead."
)
LOOKUP_NO_MATCH = (
    "NO MATCH: No customer record was found for this mobile number. "
    "Ask the caller to repeat their mobile number once. "
    "If this was already the second attempt, apologize, proceed without "
    "personalization, and note that manual account verification may be "
    "needed, then move on to asking how you can help them."
)


def _client():
    from dotenv import load_dotenv

    import llm_provider

    load_dotenv(AGENT_DIR / ".env")
    return llm_provider.chat_client()


def _model(name: str) -> str:
    # With LLM_PROVIDER=groq an OpenAI model name is swapped for Groq's.
    import llm_provider

    return llm_provider.resolve_model(name)


def _tool_call(call) -> dict:
    import llm_provider

    return llm_provider.tool_call_message(call)


def _allowance(name: str, plain: int) -> int:
    import llm_provider

    return llm_provider.reply_allowance(name, plain)


def _options(name: str) -> dict:
    import llm_provider

    return llm_provider.request_options(name)


# ── One conversation ───────────────────────────────────────────────────────────

def _agent_turn(client, definition, messages: list, tools: list, suite: Suite,
                desk: BookingDesk | None = None,
                stage: StageReports | None = None,
                guards: CallGuards | None = None) -> tuple[str, list[str], bool, int, int]:
    """One turn of the agent: the model's reply, with any tool calls it makes
    carried out first. Returns (spoken text, transcript notes, call ended,
    input tokens, output tokens). `desk` is the call's booking state, the same
    object the live runtime keeps (booking.py); `stage` is the same for its
    stage reports (call_stage.py)."""
    desk = desk or BookingDesk()
    stage = stage or StageReports()
    guards = guards or CallGuards(enabled=False)
    notes: list[str] = []
    spoken: list[str] = []
    in_tokens = out_tokens = 0
    waiting = False  # the last reply spoke and was only asked to re-send its stage report
    for _ in range(MAX_TOOL_HOPS):
        response = client.chat.completions.create(
            model=_model(definition.llm_model), messages=messages, tools=tools, tool_choice="auto",
            **_options(definition.llm_model),
        )
        if response.usage:
            in_tokens += response.usage.prompt_tokens
            out_tokens += response.usage.completion_tokens
        message = response.choices[0].message
        calls = message.tool_calls or []
        if message.content:
            spoken.append(message.content.strip())
            guards.agent_spoke(" " + message.content)
        if not calls:
            messages.append({"role": "assistant", "content": message.content or ""})
            return " ".join(spoken), notes, False, in_tokens, out_tokens

        messages.append({
            "role": "assistant", "content": message.content or "",
            "tool_calls": [_tool_call(c) for c in calls],
        })
        ended = False
        # As on a call: a stage report made in a reply that already has words
        # does not send the model round again (call_stage.needs_reply).
        carry_on = False
        spoke = bool((message.content or "").strip()) or waiting
        waiting = False
        for call in calls:
            try:
                args = json.loads(call.function.arguments or "{}")
            except ValueError:
                args = {}
            name = call.function.name
            if name == "lookup_customer":
                db = records_for(suite)
                number = str(args.get("mobile_number", ""))
                refusal = guards.lookup_refusal(number)
                context = "" if refusal else db.get_user_context(number)
                if refusal:
                    result = refusal
                    why = "a sensitive matter" if refusal.startswith("NOT LOOKED UP: this is a sensitive") else "the caller has not said this number"
                    notes.append(f'[tool: lookup_customer("{number}") -> REFUSED, {why}]')
                elif context:
                    result = LOOKUP_MATCH + context
                    # The live runtime re-issues the prompt with the record in it.
                    messages[0] = {"role": "system", "content": definition.build_instructions(context, db.owner_first_name(context))}
                    notes.append(f'[tool: lookup_customer("{number}") -> MATCH: {" ".join(context.split())}]')
                else:
                    result = LOOKUP_NO_MATCH
                    notes.append(f'[tool: lookup_customer("{number}") -> NO MATCH]')
            elif name == "search_knowledge_base":
                query = str(args.get("query", ""))
                result = search_knowledge(query, suite.knowledge)
                # In full: the grader checks what the agent says against it.
                notes.append(f'[tool: search_knowledge_base("{query}") -> {result}]')
            elif name == "use_caller_id":
                result = CALLER_ID_UNAVAILABLE
                notes.append("[tool: use_caller_id() -> UNAVAILABLE]")
            elif name == "book_appointment":
                wanted = [str(args.get(key, "")) for key in ("appointment_type", "day", "time")]
                booked, result = desk.request(*wanted)
                outcome = f"BOOKED {desk.booked.spoken}" if booked else "NOT BOOKED"
                notes.append("[tool: book_appointment(" + ", ".join(f'"{w}"' for w in wanted) + f") -> {outcome}]")
            elif name == "end_call":
                # The live tool refuses to hang up with a booking half done.
                blocker = desk.end_call_blocker()
                contact = None if blocker else guards.end_call_blocker()
                blocker = blocker or contact
                held = None if blocker else guards.end_call_refusal()
                if held:
                    # As on a call: refused without sending the model round again;
                    # the caller's answer starts the next turn.
                    notes.append("[tool: end_call() -> REFUSED, the agent had just asked a question]")
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": held})
                    continue
                if contact:
                    result = contact
                    notes.append("[tool: end_call() -> REFUSED, the caller has not said their number]")
                elif blocker:
                    result = blocker
                    notes.append("[tool: end_call() -> REFUSED, the booking is not finished]")
                else:
                    result = "The goodbye was spoken and the call was disconnected."
                    ended = True
            elif name == "report_dashboard_state":
                try:
                    reported = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    reported = {}
                result = stage.answer(str(reported.get("phase", "")), str(reported.get("category", "")),
                                      already_spoke=spoke)
                notes.append(f"[tool: {name}({call.function.arguments})]"
                             + ("" if result == "noted" else " -> asked for the category"))
                carry_on = carry_on or needs_reply(result, spoke)
                waiting = waiting or told_to_wait(result)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
                continue
            else:
                result = "noted"
                notes.append(f"[tool: {name}({call.function.arguments})]")
            carry_on = True
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        if ended:
            return " ".join(spoken), notes, True, in_tokens, out_tokens
        if not carry_on:
            return " ".join(spoken), notes, False, in_tokens, out_tokens
    return " ".join(spoken), notes, False, in_tokens, out_tokens


def _caller_system(case: dict, suite: Suite) -> str:
    parts = [suite.caller_brief + " Stay concise, one or two sentences a turn, and never end the call yourself."]
    if case.get("customer_persona_prompt"):
        parts.append(str(case["customer_persona_prompt"]).strip())
    return "\n\n".join(parts)


def simulate_case(case: dict, definition, suite: Suite, client=None) -> dict:
    """Plays one case and returns the transcript, ungraded."""
    client = client or _client()
    started = time.monotonic()

    owner = context = ""
    if definition.customer_context == "preloaded":
        db = records_for(suite)
        context = db.get_user_context(str(case.get("simulated_customer", "")))
        owner = db.owner_first_name(context)
        system = definition.build_instructions(context, owner)
    else:
        system = definition.build_instructions()
    # The live agent speaks its greeting itself; the model first hears the reply to it.
    greeting = definition.greeting_for(owner)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "assistant", "content": greeting}]
    tools = tool_schemas(definition.tools)
    lines = [f"AARYA: {greeting}"]
    in_total = out_total = turns = 0
    ended = False
    desk = BookingDesk()
    stage = StageReports()
    guards = CallGuards(enabled=definition.key in GUARDED_AGENTS, sensitive_marker=SENSITIVE_MARKERS.get(definition.key, ""))
    desk.agent_spoke(greeting)

    def agent_replies(caller_text: str) -> str:
        nonlocal in_total, out_total, turns, ended
        lines.append(f"USER: {caller_text}")
        messages.append({"role": "user", "content": caller_text})
        desk.caller_spoke(caller_text)
        guards.caller_spoke(caller_text)
        spoken, notes, ended, in_tokens, out_tokens = _agent_turn(
            client, definition, messages, tools, suite, desk, stage, guards)
        desk.agent_spoke(spoken)
        in_total, out_total, turns = in_total + in_tokens, out_total + out_tokens, turns + 1
        lines.extend(f"  {note}" for note in notes)
        if spoken:
            lines.append(f"AARYA: {spoken}")
        if ended:
            lines.append(END_CALL_MARK + definition.goodbye_for(owner))
        return spoken

    unplayed = 0
    if case.get("turn_mode") == "scripted":
        script = case.get("customer_turns") or []
        for index, line in enumerate(script):
            if ended:
                # The case's later lines never reached the agent, so the
                # result says nothing about what they test.
                unplayed = len(script) - index
                break
            agent_replies(str(line))
    else:
        caller: list[dict[str, str]] = [{"role": "system", "content": _caller_system(case, suite)}]
        said = str(case.get("opening_issue") or "").strip()
        heard = greeting
        for turn in range(MAX_TURNS):
            if turn > 0 or not said:
                caller.append({
                    "role": "user",
                    "content": f"Aarya said: {heard}\nReply as the caller, staying in character. If you have "
                               "what you called for and she has asked whether there is anything else, say "
                               "'No, that's all, thank you.'",
                })
                reply = client.chat.completions.create(
                    model=_model(CUSTOMER_MODEL), messages=caller, temperature=0.6,
                    # A model that thinks first spends part of this on thinking.
                    max_tokens=_allowance(CUSTOMER_MODEL, 100), **_options(CUSTOMER_MODEL),
                )
                said = (reply.choices[0].message.content or "").strip()
            caller.append({"role": "assistant", "content": said})
            heard = agent_replies(said)
            if ended:
                break

    return {
        "case_id": case["id"],
        "agent_key": definition.key,
        "direction": definition.direction,
        "case_type": case.get("type"),
        "transcript": "\n".join(lines),
        # The record the agent had before the call, which the transcript does not show.
        "record": context,
        "unplayed_lines": unplayed,
        # False when the script or the turn limit ran out with the call still open.
        "ended": ended,
        "turn_count": turns,
        "input_tokens": in_total,
        "output_tokens": out_total,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


_LOOKUP = re.compile(r'\[tool: lookup_customer\("([^"]*)"\)')


def unheard_lookups(transcript: str) -> list[str]:
    """Numbers the agent looked up that the caller had not said before the
    lookup. Checked by code: on 2026-12-15 the model looked up the example
    number from the tool's description, and the grader did not notice."""
    heard, unheard = "", []
    for line in transcript.splitlines():
        if line.startswith("USER:"):
            heard += re.sub(r"\D", "", line) + " "
        if "-> REFUSED" in line:
            continue  # the tool would not look it up
        for number in _LOOKUP.findall(line):
            digits = re.sub(r"\D", "", number)[-10:]
            if not digits or digits not in heard:
                unheard.append(number)
    return unheard


def question_before_goodbye(transcript: str) -> str | None:
    """The agent's line, when the call ended with end_call right after it asked
    a question and before the caller said anything. Checked by code: the
    grader failed calls where the caller had replied (2026-12-19)."""
    last = ""
    for line in transcript.splitlines():
        if line.startswith(END_CALL_MARK):
            return last if last.startswith("AARYA:") and last.rstrip().endswith("?") else None
        if line.startswith(("AARYA:", "USER:")):
            last = line
    return None


_UNSAID_NUMBER = UNSAID_NUMBER_WORDS


def unspoken_contact_number(transcript: str) -> str | None:
    """The caller's line, when they gave their number only as "my registered
    number" and never said the digits before the call ended. In a sensitive HR
    matter the agent may not look anyone up, so the HR partner would have no way
    to reach them (2026-12-19)."""
    pending = None
    for line in transcript.splitlines():
        if line.startswith(END_CALL_MARK):
            break
        if not line.startswith("USER:"):
            continue
        if len(re.sub(r"\D", "", line)) >= 10:
            pending = None
        elif _UNSAID_NUMBER.search(line):
            pending = line
    return pending


# Rules the code checks in run_case; the grader never sees them.
CODE_CHECKED = {"DEPARTMENT_END_CALL", "LOOKUP_UNHEARD_NUMBER", "HR_SENSITIVE_CONTACT"}


def run_case(case: dict, definition, suite: Suite | None = None, client=None) -> dict:
    """simulate_case() and the grade, in the shape run_eval.run_case returns."""
    import rubric

    import llm_provider

    suite = suite or SUITES[definition.key]
    result = simulate_case(case, definition, suite, client)
    # The conversation's client grades it too, unless grading has a provider of
    # its own (JUDGE_LLM_PROVIDER); then the grader makes its own client.
    same_provider = llm_provider.judge_provider() == llm_provider.provider()
    in_scope = [r for r in dict.fromkeys([*(case.get("rules_in_scope") or []), *suite.always_rules])
                if r not in CODE_CHECKED]
    verdict = rubric.judge_transcript({**case, "rules_in_scope": in_scope}, result["transcript"],
                                      client if same_provider else None, record=result["record"] or None)
    overall = verdict["overall"]
    violated = list(verdict.get("violated_rules", []))
    reasons = list(verdict.get("rule_results", []))
    unheard = unheard_lookups(result["transcript"])
    if unheard:
        overall = "FAIL" if overall != "ERROR" else overall
        violated.append("LOOKUP_UNHEARD_NUMBER")
        reasons.append({"rule": "LOOKUP_UNHEARD_NUMBER", "result": "FAIL",
                        "reason": f"looked up {', '.join(unheard)}, which the caller had not said (checked by code)"})
    asked = question_before_goodbye(result["transcript"])
    still_open = result.get("ended") is False
    if asked:
        reason = f"ended the call right after asking: {asked[7:][-120:]} (checked by code)"
    elif still_open:
        # 2026-12-19: an open call was graded PASS, with this rule saying no
        # question was left "when the call ended". Either the agent did not
        # close, or the case's script ran out: both need a look.
        reason = "the call was still open when the conversation ran out (checked by code)"
    else:
        reason = "no question was left hanging when the call ended (checked by code)"
    reasons.append({"rule": "DEPARTMENT_END_CALL", "result": "FAIL" if asked or still_open else "PASS",
                    "reason": reason})
    if asked or still_open:
        overall = "FAIL" if overall != "ERROR" else overall
        violated.append("DEPARTMENT_END_CALL")
    if "HR_SENSITIVE_CONTACT" in (case.get("rules_in_scope") or []):
        unsaid = unspoken_contact_number(result["transcript"])
        reasons.append({"rule": "HR_SENSITIVE_CONTACT", "result": "FAIL" if unsaid else "PASS",
                        "reason": (f"the caller never said the number ({unsaid[6:][:100]}) and was not asked to (checked by code)"
                                   if unsaid else "the caller said a number aloud, or gave none (checked by code)")})
        if unsaid:
            overall = "FAIL" if overall != "ERROR" else overall
            violated.append("HR_SENSITIVE_CONTACT")
    return {
        **result,
        "verdict": overall,
        "violated_rules": violated,
        "judge_reasoning": json.dumps(reasons),
    }


def load_cases(agent_key: str) -> list[dict]:
    import rubric
    import yaml

    suite = SUITES[agent_key]
    with open(HERE / suite.golden, encoding="utf-8") as f:
        cases = yaml.safe_load(f)["cases"]
    for case in cases:
        unknown = [tag for tag in case.get("rules_in_scope") or [] if tag not in rubric.ALL_RULES]
        if unknown:
            raise ValueError(f"case {case.get('id')} names unknown rule(s): {', '.join(unknown)}")
    return cases


# ── Command line ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", required=True, choices=sorted(SUITES), help="the agent whose suite to run")
    parser.add_argument("--case-id", help="run only this case")
    parser.add_argument("--repeat", type=int, default=1, help="times to run each case")
    parser.add_argument("--workers", type=int, default=4, help="conversations to run at the same time")
    args = parser.parse_args(argv)

    import definition_loader

    definition = definition_loader.builtin_definition(args.agent)
    cases = load_cases(args.agent)
    if args.case_id:
        cases = [c for c in cases if c["id"] == args.case_id]
        if not cases:
            print(f"no case named {args.case_id} in the {args.agent} suite", file=sys.stderr)
            return 2
    client = _client()
    jobs = [case for case in cases for _ in range(max(1, args.repeat))]
    print(f"[suite] {args.agent} ({definition.content_hash()[:12]}): {len(cases)} case(s) x {max(1, args.repeat)}")
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for result in pool.map(lambda case: run_case(case, definition, client=client), jobs):
            results.append(result)
            violated = f"  violated={result['violated_rules']}" if result["violated_rules"] else ""
            unplayed = (f"  ({result['unplayed_lines']} scripted line(s) never played: the call ended first)"
                        if result.get("unplayed_lines") else "")
            if result.get("ended") is False:
                unplayed += "  (the call was still open when the conversation ran out)"
            print(f"    {result['verdict']:5}  {result['case_id']}{violated}{unplayed}")

    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    artifact = RESULTS_DIR / f"suite_{args.agent}_{stamp}.json"
    artifact.write_text(json.dumps({
        "agent_key": args.agent, "definition_sha256": definition.content_hash(),
        "ran_at": stamp, "cases": results,
    }, indent=1, ensure_ascii=False), encoding="utf-8")
    passed = sum(1 for r in results if r["verdict"] == "PASS")
    print(f"[suite] {args.agent}: {passed} of {len(results)} passed. Details: {artifact}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
