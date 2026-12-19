"""The runtime and the definition loader, without LiveKit, a network or keys.

What a call says to the LLM is covered by test_agent_snapshot.py. These tests
cover what the runtime DOES around a call: which definition it picks, the order
of side effects when a call ends, and the identity lookup.

    pip install pytest python-dotenv pandas openpyxl "httpx>=0.27" \
        "livekit-agents[openai,mcp]~=1.2" "livekit-plugins-sarvam~=1.2" "livekit-plugins-silero~=1.2"
    pytest tests/test_agent_runtime.py
"""

import asyncio
import dataclasses
import json
import os
import sys
import types

import httpx
import pytest

pytest.importorskip("livekit.plugins.openai")
pytest.importorskip("livekit.plugins.sarvam")
pytest.importorskip("livekit.plugins.silero")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("OPENAI_API_KEY", "sk-test-not-a-real-key")
os.environ.setdefault("SARVAM_API_KEY", "test-not-a-real-key")

import agent_inbound  # noqa: E402
import agent_outbound  # noqa: E402
import agent_runtime  # noqa: E402
import definition_loader  # noqa: E402
from agent_definition import AgentDefinition  # noqa: E402

OUTBOUND = agent_outbound.DEFINITION
INBOUND = agent_inbound.DEFINITION
# An agent that does not track its call's stage, as the department agents do not.
PLAIN = dataclasses.replace(
    OUTBOUND, ops_dashboard=False, tools=("book_appointment", "end_call", "search_knowledge_base"),
)
# Definitions published before stages were worked out in code list the
# reporting tool, and the model reports its own stage. The hosted dashboard may
# still serve one, so that way keeps working.
REPORTING_OUTBOUND = dataclasses.replace(
    OUTBOUND, tools=tuple(sorted((*OUTBOUND.tools, "report_dashboard_state"))),
)
REPORTING_INBOUND = dataclasses.replace(
    INBOUND, tools=tuple(sorted((*INBOUND.tools, "report_dashboard_state"))),
)
ROOM = "web-call-test"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("MERIDIAN_API_KEY", "MERIDIAN_API_URL", "AGENT_DEFINITIONS", "AGENT_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DASHBOARD_STATE_PATH", str(tmp_path / "dashboard_state.json"))
    monkeypatch.setenv("OUTBOUND_DASHBOARD_STATE_PATH", str(tmp_path / "dashboard_state_outbound.json"))
    monkeypatch.setenv("AGENT_ENV_FILE", str(tmp_path / ".env"))
    # The knowledge base is not under test, and opening it rewrites its file.
    monkeypatch.setattr(agent_runtime, "open_knowledge_collection", lambda name, log: (None, None))
    definition_loader._warned.clear()


# ── The built-in definitions ──────────────────────────────────────────────────

def test_builtin_definitions_survive_json():
    for definition in (OUTBOUND, INBOUND):
        again = AgentDefinition.from_dict(json.loads(json.dumps(definition.to_dict())))
        assert again == definition
        assert again.content_hash() == definition.content_hash()


def test_builtin_definitions_assemble_the_same_prompt_as_their_module():
    record = "- Owner name: Kavita\n- Pet name: Bruno\n- Last service / appointment type: Grooming"
    assert OUTBOUND.build_instructions(record, "Kavita") == agent_outbound.build_instructions(record, "Kavita")
    assert INBOUND.build_instructions() == agent_inbound.build_instructions()
    assert INBOUND.build_instructions(record, "Kavita") == agent_inbound.build_instructions(record, "Kavita")


def test_eval_harness_can_still_swap_the_prompt(monkeypatch):
    """tests/eval/run_eval.py replaces the module's BASE_RULES / CALL_FLOW and
    calls build_instructions to try a prompt variant."""
    monkeypatch.setattr(agent_outbound, "BASE_RULES", "VARIANT RULES")
    monkeypatch.setattr(agent_outbound, "CALL_FLOW", "VARIANT FLOW")
    assert agent_outbound.build_instructions("", "") == "VARIANT RULES\n\nVARIANT FLOW"
    monkeypatch.setattr(agent_inbound, "BASE_RULES", "VARIANT RULES")
    monkeypatch.setattr(agent_inbound, "CALL_FLOW", "VARIANT FLOW")
    assert agent_inbound.build_instructions() == "VARIANT RULES\n\nVARIANT FLOW"


def test_spoken_lines_are_the_ones_the_agents_always_used():
    assert OUTBOUND.greeting_for("Kavita") == "Good morning, am I speaking with Kavita? This is Aarya calling from Vetic."
    assert OUTBOUND.greeting_for("") == "Good morning, this is Aarya calling from Vetic. May I confirm who I'm speaking with?"
    assert OUTBOUND.goodbye_for("Kavita") == "Thank you, Kavita. Take care, and we'll be in touch shortly. Goodbye."
    assert OUTBOUND.goodbye_for("") == "Thank you. Take care, and we'll be in touch shortly. Goodbye."
    assert OUTBOUND.goodbye_for("Kavita", silence=True) == (
        "I'm sorry, I did not hear anything from you, Kavita. I will call you back after some time. Thank you, Goodbye."
    )
    assert OUTBOUND.goodbye_for("", silence=True) == (
        "I'm sorry, I did not hear anything from you. I will call you back after some time. Thank you, Goodbye."
    )
    assert INBOUND.greeting_for("") == "Hello! Good morning, this is Aarya from Vetic Pet Care. How can I help you today?"
    assert INBOUND.goodbye_for("Kavita") == "Thank you for calling Vetic, Kavita. Take care. Goodbye."
    assert INBOUND.goodbye_for("") == "Thank you for calling Vetic. Take care. Goodbye."
    assert INBOUND.goodbye_for("Kavita", silence=True) == (
        "I'm sorry, I did not hear anything from you, Kavita. Please feel free to call us back. Thank you, Goodbye."
    )
    assert INBOUND.goodbye_for("", silence=True) == (
        "I'm sorry, I did not hear anything from you. Please feel free to call us back. Thank you, Goodbye."
    )
    assert OUTBOUND.silence.nudge == INBOUND.silence.nudge == "Hello? Are you still there?"
    assert (OUTBOUND.silence.timeout_seconds, OUTBOUND.silence.max_nudges) == (15, 2)
    assert (INBOUND.silence.timeout_seconds, INBOUND.silence.max_nudges) == (15, 2)


def test_turn_handling_is_what_each_agent_always_passed():
    assert agent_runtime.turn_handling_spec(OUTBOUND) == {
        "turn_detector_kwargs": {"unlikely_threshold": {"en": 0.40}},
        "preemptive_generation": {"preemptive_tts": True},
        "endpointing": {"max_delay": 1.5},
        "interruption": {"min_duration": 0.5, "min_words": 0},
    }
    assert agent_runtime.turn_handling_spec(INBOUND) == {
        "turn_detector_kwargs": {},
        "preemptive_generation": {"preemptive_tts": True},
        "endpointing": {"max_delay": 2.5},
        "interruption": {"min_duration": 0.5, "min_words": 0},
    }


def test_each_direction_keeps_its_own_latency_log_and_logger(monkeypatch):
    monkeypatch.setenv("LATENCY_CSV_PATH", "out.csv")
    monkeypatch.setenv("INBOUND_LATENCY_CSV_PATH", "in.csv")
    assert agent_runtime.latency_csv_for(OUTBOUND) == "out.csv"
    assert agent_runtime.latency_csv_for(INBOUND) == "in.csv"
    assert agent_runtime.logger_for(OUTBOUND).name == "vetic-agent"
    assert agent_runtime.logger_for(INBOUND).name == "vetic-agent-inbound"


# ── Ending a call ─────────────────────────────────────────────────────────────

class FakeSession:
    def __init__(self, log):
        self.log = log

    def say(self, text, allow_interruptions=True):
        self.log.append(("say", text))

        class Handle:
            async def wait_for_playout(handle_self):
                self.log.append(("playout_done",))

        return Handle()


@pytest.fixture
def effects(monkeypatch):
    """Records, in order, everything end_call does to the outside world."""
    log = []

    async def fake_delete(room_name):
        log.append(("delete_room", room_name))

    def fake_event(call_id, direction, event_type, payload=None):
        log.append(("event", direction, event_type, dict(payload or {})))

    job = types.SimpleNamespace(room=types.SimpleNamespace(name=ROOM, remote_participants={}))
    monkeypatch.setattr(agent_runtime, "delete_livekit_room", fake_delete)
    monkeypatch.setattr(agent_runtime, "fire_event", fake_event)
    monkeypatch.setattr(agent_runtime, "get_job_context", lambda: job)
    return log


def tool(agent, name):
    return next(t for t in agent.tools if t.info.name == name)


def end_call(agent, log):
    ctx = types.SimpleNamespace(session=FakeSession(log))
    asyncio.run(tool(agent, "end_call")(ctx))


def test_without_stage_tracking_the_end_is_reported_after_hanging_up(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    end_call(agent, effects)
    assert effects == [
        ("say", "Thank you, Kavita. Take care, and we'll be in touch shortly. Goodbye."),
        ("playout_done",),
        ("delete_room", ROOM),
        ("event", "outbound", "call_ended", {"owner": "Kavita", "reason": "normal"}),
    ]
    assert agent.call_ended_reported is True


def test_without_stage_tracking_a_silence_ending_uses_the_callback_goodbye(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "")
    agent.silence_end = True
    end_call(agent, effects)
    assert effects[0] == (
        "say", "I'm sorry, I did not hear anything from you. I will call you back after some time. Thank you, Goodbye.",
    )
    assert effects[-1] == ("event", "outbound", "call_ended", {"owner": "", "reason": "silence_timeout"})


def test_without_stage_tracking_the_end_is_not_reported_if_the_room_could_not_be_closed(effects, monkeypatch):
    async def failing_delete(room_name):
        raise RuntimeError("livekit unavailable")

    monkeypatch.setattr(agent_runtime, "delete_livekit_room", failing_delete)
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    end_call(agent, effects)
    assert [e[0] for e in effects] == ["say", "playout_done"]
    # Left for the shutdown fallback, which reports "caller_disconnected".
    assert agent.call_ended_reported is False


def test_inbound_reports_the_end_with_dashboard_state_before_the_goodbye(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    end_call(agent, effects)
    kinds = [e[0] for e in effects]
    assert kinds == ["event", "say", "playout_done", "delete_room"]
    _, direction, event_type, payload = effects[0]
    assert (direction, event_type) == ("inbound", "call_ended")
    assert payload["active"] is False and payload["phase"] == "Ended" and payload["identified"] is False
    assert effects[1] == ("say", "Thank you for calling Vetic. Take care. Goodbye.")
    assert agent.call_ended_reported is True
    written = json.loads((tmp_path / "dashboard_state.json").read_text(encoding="utf-8"))
    assert written["phase"] == "Ended" and written["active"] is False


def outbound_state(tmp_path):
    return json.loads((tmp_path / "dashboard_state_outbound.json").read_text(encoding="utf-8"))


def test_outbound_reports_the_end_with_its_stage_before_the_goodbye(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    end_call(agent, effects)
    assert [e[0] for e in effects] == ["event", "say", "playout_done", "delete_room"]
    _, direction, event_type, payload = effects[0]
    assert (direction, event_type) == ("outbound", "call_ended")
    assert payload["phase"] == "Ended" and payload["active"] is False and payload["reason"] == "normal"
    assert effects[1] == ("say", "Thank you, Kavita. Take care, and we'll be in touch shortly. Goodbye.")
    assert agent.call_ended_reported is True
    assert outbound_state(tmp_path)["phase"] == "Ended"


def test_outbound_silence_ending_says_so_in_what_it_reports(effects):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "")
    agent.silence_end = True
    end_call(agent, effects)
    assert effects[0][3]["reason"] == "silence_timeout"
    assert effects[1] == (
        "say", "I'm sorry, I did not hear anything from you. I will call you back after some time. Thank you, Goodbye.",
    )


def test_outbound_starts_with_the_customer_already_on_the_calling_page(tmp_path):
    """Its own state file, so the inbound page never shows an outbound call."""
    agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    written = outbound_state(tmp_path)
    assert written["phase"] == "Introduction" and written["active"] is True and written["identified"] is True
    assert (written["owner"], written["pet"], written["service"], written["city"]) == (
        "Mrs. Kavita Sharma", "Bruno", "Grooming", "Bengaluru",
    )
    assert not (tmp_path / "dashboard_state.json").exists()


def test_outbound_reports_its_stage(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(REPORTING_OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    result = asyncio.run(tool(agent, "report_dashboard_state")(
        phase="Offering Resolution", category="Pet got a cut or injury during grooming session",
        resolution="A free clinic visit with a senior vet.",
    ))
    assert result == "noted"
    _, direction, event_type, payload = effects[-1]
    assert (direction, event_type) == ("outbound", "phase_change")
    assert payload["phase"] == "Offering Resolution" and payload["owner"] == "Mrs. Kavita Sharma"
    written = outbound_state(tmp_path)
    assert written["phase"] == "Offering Resolution"
    assert written["resolution"] == "A free clinic visit with a senior vet."
    assert not (tmp_path / "dashboard_state.json").exists()


def test_a_call_that_skipped_the_lookup_report_is_asked_for_its_category(effects, tmp_path):
    """The live outbound call of 2026-12-05 went from Listening straight to
    Offering Resolution, and ended with no category on the calling page."""
    agent = agent_runtime.ConfiguredAgent(REPORTING_OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    report = tool(agent, "report_dashboard_state")
    assert asyncio.run(report(phase="Listening")) == "noted"
    answer = asyncio.run(report(phase="Offering Resolution", resolution="A free clinic visit."))
    assert answer.startswith("noted, but the complaint category has not been reported")
    assert outbound_state(tmp_path)["category"] == ""

    category = "Pet got a cut or injury during grooming session"
    assert asyncio.run(report(phase="Offering Resolution", category=category)) == "noted"
    assert outbound_state(tmp_path)["category"] == category
    assert outbound_state(tmp_path)["resolution"] == "A free clinic visit."
    assert effects[-1][3]["category"] == category
    assert asyncio.run(report(phase="Wrapping Up")) == "noted"


def chunk(content=None, tool_calls=()):
    return types.SimpleNamespace(delta=types.SimpleNamespace(content=content, tool_calls=list(tool_calls)))


def run_llm_node(agent, monkeypatch, chunks):
    async def fake_default(self, chat_ctx, tools, model_settings):
        for c in chunks:
            yield c

    monkeypatch.setattr(agent_runtime.Agent.default, "llm_node", fake_default)

    async def collect():
        return [c async for c in agent.llm_node(None, [], None)]

    return asyncio.run(collect())


def test_the_agent_knows_whether_the_reply_it_is_writing_has_words_yet(monkeypatch):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    spoken = [chunk("Could you share "), chunk("what happened?"), chunk(tool_calls=["report_dashboard_state"])]
    assert run_llm_node(agent, monkeypatch, spoken) == spoken  # the reply itself is passed on untouched
    assert agent._spoke_this_reply is True

    # A reply that is only a tool call, and one that is only white space.
    run_llm_node(agent, monkeypatch, [chunk(tool_calls=["report_dashboard_state"]), chunk(" \n")])
    assert agent._spoke_this_reply is False
    run_llm_node(agent, monkeypatch, ["plain text"])
    assert agent._spoke_this_reply is True


def test_a_stage_report_after_the_agent_has_spoken_does_not_send_the_model_round_again(effects, tmp_path):
    """The live outbound call of 2026-12-05 (web-call-cff7349b): the agent asked
    "could you share what happened?", reported Listening, was sent round again
    by the tool's answer and offered a resolution before the customer spoke."""
    agent = agent_runtime.ConfiguredAgent(REPORTING_OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    report = tool(agent, "report_dashboard_state")

    agent._spoke_this_reply = True
    result = asyncio.run(report(phase="Listening"))
    assert isinstance(result, agent_runtime.ToolResult)
    assert result.output == "noted" and result.reply_required is False
    assert outbound_state(tmp_path)["phase"] == "Listening"  # still recorded and reported
    assert effects[-1][2] == "phase_change"

    # Reported before saying anything: the model has to carry on and speak.
    agent._spoke_this_reply = False
    assert asyncio.run(report(phase="Listening")) == "noted"

    # A missing category is asked for whether or not the agent has spoken.
    agent._spoke_this_reply = True
    answer = asyncio.run(report(phase="Offering Resolution"))
    assert isinstance(answer, str) and answer.startswith("noted, but the complaint category")
    assert answer.endswith("say nothing more and wait for the customer.")


def test_the_reply_that_re_sends_a_missing_category_counts_as_having_spoken(monkeypatch):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)

    def history(*outputs):
        items = [types.SimpleNamespace(type="message", role="user")]
        items += [types.SimpleNamespace(type="function_call_output", output=o) for o in outputs]
        return types.SimpleNamespace(items=items)

    async def nothing(self, chat_ctx, tools, model_settings):
        return
        yield

    monkeypatch.setattr(agent_runtime.Agent.default, "llm_node", nothing)

    def spoke_after(chat_ctx):
        async def run():
            return [c async for c in agent.llm_node(chat_ctx, [], None)]

        asyncio.run(run())
        return agent._spoke_this_reply

    asked_after_words = agent_runtime.StageReports().answer("Offering Resolution", already_spoke=True)
    assert spoke_after(history(asked_after_words)) is True
    assert spoke_after(history("BOOKED: clinic visit, 10 AM tomorrow.", asked_after_words)) is True
    assert spoke_after(history("noted")) is False
    assert spoke_after(history(agent_runtime.StageReports().answer("Offering Resolution"))) is False
    assert spoke_after(history()) is False  # a reply to the customer, not to a tool


from livekit.agents import llm as lk  # noqa: E402
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS  # noqa: E402


class ScriptedModel(lk.LLM):
    """A stand-in model for the framework's own reply loop: answers each request
    from a queue of [("words", text) | (tool name, arguments), ...] replies."""

    def __init__(self, replies):
        super().__init__()
        self.replies = [list(r) for r in replies]
        self.requests = 0

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kwargs):
        self.requests += 1
        reply = self.replies.pop(0) if self.replies else [("words", "A REPLY NOBODY ASKED FOR.")]

        class Stream(lk.LLMStream):
            async def _run(stream):
                for n, (kind, value) in enumerate(reply):
                    if kind == "words":
                        delta = lk.ChoiceDelta(role="assistant", content=value)
                    else:
                        delta = lk.ChoiceDelta(role="assistant", tool_calls=[
                            lk.FunctionToolCall(name=kind, arguments=json.dumps(value), call_id=f"call-{self.requests}-{n}")])
                    stream._event_ch.send_nowait(lk.ChatChunk(id="scripted", delta=delta))
                    await asyncio.sleep(0)

        return Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options or DEFAULT_API_CONNECT_OPTIONS)


def one_turn_on_the_real_reply_loop(monkeypatch, replies):
    """One customer line through LiveKit's own AgentSession, in text. Returns
    (what the agent said, how many times the model was asked, the agent)."""
    model = ScriptedModel(replies)
    monkeypatch.setattr(agent_runtime, "build_llm", lambda *a, **k: model)
    agent = agent_runtime.ConfiguredAgent(REPORTING_OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)

    async def run():
        async with agent_runtime.AgentSession() as session:
            await session.start(agent)
            result = await asyncio.wait_for(session.run(user_input="Yes, we can talk."), 30)
            return [e.item.text_content for e in result.events
                    if getattr(e.item, "type", "") == "message" and e.item.role == "assistant"]

    return asyncio.run(run()), model.requests, agent


CUT = "Pet got a cut or injury during grooming session"


def test_on_the_real_reply_loop_a_stage_report_after_words_ends_the_turn(effects, tmp_path, monkeypatch):
    """The live outbound call of 2026-12-05 (web-call-cff7349b), on the
    framework's own loop: the question, a Listening report, and nothing more.
    Before, the model was asked again and went on to offer a resolution."""
    said, requests, agent = one_turn_on_the_real_reply_loop(monkeypatch, [
        [("words", "Could you please share what happened?"), ("report_dashboard_state", {"phase": "Listening"})],
        [("report_dashboard_state", {"phase": "Resolution Lookup", "category": CUT}),
         ("words", "I am sorry to hear that. I would like to offer a free consultation.")],
    ])
    assert said == ["Could you please share what happened?"]
    assert requests == 1
    assert outbound_state(tmp_path)["phase"] == "Listening"


def test_on_the_real_reply_loop_a_report_made_before_any_words_is_followed_by_the_words(effects, tmp_path, monkeypatch):
    said, requests, agent = one_turn_on_the_real_reply_loop(monkeypatch, [
        [("report_dashboard_state", {"phase": "Offering Resolution", "category": CUT})],
        [("words", "I would like to offer a free clinic consultation. Is that okay for you?")],
    ])
    assert said == ["I would like to offer a free clinic consultation. Is that okay for you?"]
    assert requests == 2


def test_on_the_real_reply_loop_a_missing_category_is_fetched_without_more_talk(effects, tmp_path, monkeypatch):
    said, requests, agent = one_turn_on_the_real_reply_loop(monkeypatch, [
        [("words", "I would like to offer a free consultation."), ("report_dashboard_state", {"phase": "Offering Resolution"})],
        [("report_dashboard_state", {"phase": "Offering Resolution", "category": CUT})],
    ])
    assert said == ["I would like to offer a free consultation."]
    assert requests == 2  # the offer, then the corrected report: no third round
    assert outbound_state(tmp_path)["category"] == CUT


def test_neither_agent_reports_its_own_stage_any_more():
    """Each report was one more model request before the agent spoke."""
    for module in (agent_inbound, agent_outbound):
        assert "report_dashboard_state" not in module.build_instructions("", "")
        assert "DASHBOARD REPORTING RULE" not in module.build_instructions("", "")
        assert "report_dashboard_state" not in module.DEFINITION.tools
        assert module.DEFINITION.ops_dashboard is True


def test_inbound_starts_with_a_fresh_dashboard_state_and_an_agent_without_stage_tracking_has_none(tmp_path):
    inbound = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    written = json.loads((tmp_path / "dashboard_state.json").read_text(encoding="utf-8"))
    assert written["phase"] == "Introduction" and written["active"] is True
    assert set(written) == {
        "active", "identified", "phase", "category", "resolution",
        "owner", "pet", "service", "date", "clinic", "city", "updated_at",
    }
    assert inbound.owner_name == ""

    (tmp_path / "dashboard_state.json").unlink()
    plain = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    assert plain._dashboard_state is None
    assert not (tmp_path / "dashboard_state.json").exists()
    assert not (tmp_path / "dashboard_state_outbound.json").exists()
    assert plain.owner_name == "Kavita"


def test_report_dashboard_state_records_the_phase(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(REPORTING_INBOUND, "prompt", "hello")
    result = asyncio.run(tool(agent, "report_dashboard_state")(
        phase="Resolution Lookup", category="Rash or allergy after grooming",
    ))
    assert result == "noted"
    _, direction, event_type, payload = effects[-1]
    assert (direction, event_type) == ("inbound", "phase_change")
    assert payload["phase"] == "Resolution Lookup" and payload["category"] == "Rash or allergy after grooming"
    written = json.loads((tmp_path / "dashboard_state.json").read_text(encoding="utf-8"))
    assert written["phase"] == "Resolution Lookup"


# ── Booking an appointment ────────────────────────────────────────────────────

def book(agent, **wanted):
    return asyncio.run(tool(agent, "book_appointment")(**wanted))


def caller_speaks(agent):
    asyncio.run(agent.on_user_turn_completed(None, None))


def test_only_agents_that_switch_the_booking_tool_on_have_it():
    inbound = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    outbound = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita")
    assert "book_appointment" in [t.info.name for t in inbound.tools]
    assert "book_appointment" in [t.info.name for t in outbound.tools]

    without = dataclasses.replace(PLAIN, tools=("end_call", "search_knowledge_base"))
    agent = agent_runtime.ConfiguredAgent(without, "prompt", "hello", "Kavita")
    assert "book_appointment" not in [t.info.name for t in agent.tools]


def test_both_agents_are_told_to_book_through_the_tool():
    for module in (agent_inbound, agent_outbound):
        prompt = module.build_instructions("", "")
        assert "The ONLY way to book one is the `book_appointment` tool" in prompt
        assert "STEP 4 — CONFIRM (after `book_appointment` has answered BOOKED)" in prompt


def test_an_outbound_call_books_only_a_time_the_customer_agreed_to(effects):
    """The live outbound call of 2026-12-05, with the tool: "tomorrow morning"
    is not booked, 10 AM is booked once the customer has said yes to it, and
    the call cannot end before they have heard the confirmation."""
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    caller_speaks(agent)
    answer = book(agent, appointment_type="grooming", day="tomorrow", time="morning")
    assert answer.startswith("NOT BOOKED:") and "Would 10 AM tomorrow work for you?" in answer
    assert asyncio.run(tool(agent, "end_call")(ctx)).startswith("NOT ENDED:")

    caller_speaks(agent)  # "Yes, that works."
    answer = book(agent, appointment_type="grooming", day="tomorrow", time="10 AM")
    assert answer.startswith("BOOKED: grooming, 10 AM tomorrow.")
    assert asyncio.run(tool(agent, "end_call")(ctx)).startswith("NOT ENDED:")  # not yet told
    # Nothing said and the room still open; the booking itself is reported as a promise.
    assert [e[:3] for e in effects] == [("event", "outbound", "commitment")]

    caller_speaks(agent)  # heard the confirmation, "that's all"
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None
    assert [e[0] for e in effects] == ["event", "event", "say", "playout_done", "delete_room"]
    assert effects[1][1:3] == ("outbound", "call_ended") and effects[1][3]["reason"] == "normal"


def test_a_specific_time_is_booked():
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    answer = book(agent, appointment_type="clinic visit", day="tomorrow", time="6 PM")
    assert answer.startswith("BOOKED: clinic visit, 6 PM tomorrow.")
    assert agent.booking.booked.spoken == "6 PM tomorrow"


def test_a_window_is_not_booked():
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    answer = book(agent, appointment_type="clinic visit", day="tomorrow", time="between 6 and 9 PM")
    assert answer.startswith("NOT BOOKED:") and "Would 6 PM tomorrow work for you?" in answer
    assert agent.booking.booked is None


def test_the_call_does_not_end_with_a_booking_half_done(effects):
    """The caller offered a window, agreed to the time the agent proposed, and
    the agent tried to hang up instead of booking it."""
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    caller_speaks(agent)
    book(agent, appointment_type="clinic visit", day="tomorrow", time="between 6 and 9 PM")
    caller_speaks(agent)  # "Yes, that works."

    ctx = types.SimpleNamespace(session=FakeSession(effects))
    answer = asyncio.run(tool(agent, "end_call")(ctx))
    assert answer.startswith("NOT ENDED:") and "book_appointment" in answer
    assert effects == []  # nothing said, nothing reported, the room is still open
    assert agent.call_ended_reported is False

    book(agent, appointment_type="clinic visit", day="tomorrow", time="6 PM")
    answer = asyncio.run(tool(agent, "end_call")(ctx))
    assert answer.startswith("NOT ENDED:") and "6 PM tomorrow" in answer  # booked, but the caller was not told
    assert [e[:3] for e in effects] == [("event", "inbound", "commitment")]  # the booking, and nothing else

    caller_speaks(agent)  # they heard the confirmation and the closing question, and answered
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None
    assert [e[0] for e in effects] == ["event", "event", "say", "playout_done", "delete_room"]


def test_a_department_agent_does_not_hang_up_on_its_own_question(effects):
    """The model asked "Is there anything else I can help you with?" and called
    end_call in the same reply (2026-12-15 test conversations). On a department
    agent the tool refuses quietly, twice at most a call."""
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_collections"), "prompt", "hello")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    caller_speaks(agent)
    agent.guards.agent_spoke("I have noted that. Is there anything else ")
    agent.guards.agent_spoke("I can help you with?")
    answer = asyncio.run(tool(agent, "end_call")(ctx))
    assert isinstance(answer, agent_runtime.ToolResult)
    assert answer.output.startswith("NOT ENDED:") and answer.reply_required is False
    assert effects == []  # nothing said, nothing reported, the room is still open

    caller_speaks(agent)  # "No, that's all."
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None
    assert "delete_room" in [e[0] for e in effects]


def test_the_streamed_reply_is_what_the_question_hold_checks(effects, monkeypatch):
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_onboarding"), "prompt", "hello")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    caller_speaks(agent)  # "He'll be back by 8 PM."
    run_llm_node(agent, monkeypatch, [chunk("Shall I note 8 PM this evening "), chunk("for a call with Karthik?"),
                                      chunk(tool_calls=["end_call"])])
    assert asyncio.run(tool(agent, "end_call")(ctx)).output.startswith("NOT ENDED:")
    caller_speaks(agent)  # "Yes."
    run_llm_node(agent, monkeypatch, [chunk("I have noted 8 PM this evening."), chunk(tool_calls=["end_call"])])
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None


def test_the_question_hold_never_keeps_a_call_open_for_ever(effects):
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_hr"), "prompt", "hello")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    for _ in range(2):
        caller_speaks(agent)
        agent.guards.agent_spoke("Is there anything else?")
        assert asyncio.run(tool(agent, "end_call")(ctx)).output.startswith("NOT ENDED:")
    caller_speaks(agent)
    agent.guards.agent_spoke("Is there anything else?")
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None


def test_the_hr_agent_looks_nobody_up_once_it_has_passed_on_a_sensitive_matter(effects, monkeypatch):
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_hr"), "prompt", "hello")
    lookup = tool(agent, "lookup_customer")
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="My manager keeps making comments.")))
    run_llm_node(agent, monkeypatch, [chunk("I am passing this to an HR partner "), chunk("who will contact you directly. "),
                                      chunk("Is there a number or time you prefer?")])
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="My number is 9876543210.")))
    assert asyncio.run(lookup(mobile_number="9876543210")).startswith("NOT LOOKED UP: this is a sensitive matter")


def test_the_hr_agent_asks_for_a_number_it_was_only_told_about(effects):
    """2026-12-19: 'contact me on my registered number in the morning. There is
    nothing else.' and the call ended with no way to reach her."""
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_hr"), "prompt", "hello")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="A colleague threatened me.")))
    agent.guards.agent_spoke("I am passing this to an HR partner who will contact you directly. "
                             "Is there a number or time you prefer?")
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(
        text_content="Please contact me on my registered number in the morning. There is nothing else.")))
    answer = asyncio.run(tool(agent, "end_call")(ctx))
    assert isinstance(answer, str) and answer.startswith("NOT ENDED: they gave their number only as")
    assert effects == []
    agent.guards.agent_spoke("Could you tell me that number, so the HR partner can reach you?")
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="I'd rather not.")))
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None  # asked once; then the call ends
    assert "delete_room" in [e[0] for e in effects]


def test_the_support_agents_hang_up_as_before(effects):
    """The guards are for the department agents until the support agents' own
    test sets have run with them."""
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    caller_speaks(agent)
    agent.guards.agent_spoke("Is there anything else I can help you with?")
    assert asyncio.run(tool(agent, "end_call")(ctx)) is None
    assert agent.guards.lookup_refusal("9876543210") is None


def test_a_department_agent_looks_up_only_a_number_the_caller_said(effects, customer_db):
    import definition_loader
    agent = agent_runtime.ConfiguredAgent(definition_loader.builtin_definition("vetic_hr"), "prompt", "hello")
    lookup = tool(agent, "lookup_customer")
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="My salary is 2000 short.")))
    assert asyncio.run(lookup(mobile_number="2000")).startswith("NOT LOOKED UP:")
    assert asyncio.run(lookup(mobile_number="9876543210")).startswith("NOT LOOKED UP:")
    asyncio.run(agent.on_user_turn_completed(None, types.SimpleNamespace(text_content="It's 98765 43210.")))
    assert asyncio.run(lookup(mobile_number="9876543210")).startswith("MATCH FOUND.")


def test_the_booking_desk_hears_the_call_and_refuses_a_time_the_caller_never_agreed_to():
    """The live call of 2026-12-05, as the runtime sees it: each time the caller
    finishes speaking it is given the conversation so far and the new line."""
    def line(item_id, role, text):
        return types.SimpleNamespace(id=item_id, role=role, text_content=text)

    def caller_says(agent, history, text):
        asyncio.run(agent.on_user_turn_completed(types.SimpleNamespace(items=history), line("new", "user", text)))

    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    history = [line("a1", "assistant", "Hello, how can I help you today?")]
    caller_says(agent, history, "Book me for tomorrow morning")
    history += [line("u1", "user", "Book me for tomorrow morning"),
                line("tool", None, None),   # a tool call sits in the history too and is not speech
                line("a2", "assistant", "Would 10 AM tomorrow work for you?")]
    caller_says(agent, history, "Book anytime between 6 AM to 9 PM.")

    answer = book(agent, appointment_type="grooming", day="tomorrow", time="6 PM")
    assert answer.startswith("NOT BOOKED: the caller has not said 6 PM")
    assert agent.booking.booked is None

    history += [line("u2", "user", "Book anytime between 6 AM to 9 PM."),
                line("a3", "assistant", "Would 6 PM tomorrow work for you?")]
    caller_says(agent, history, "Yes, sure.")
    answer = book(agent, appointment_type="grooming", day="tomorrow", time="6 PM")
    assert answer.startswith("BOOKED: grooming, 6 PM tomorrow.")


# ── Promises made on the call ─────────────────────────────────────────────────

def promises(effects):
    return [e[3] for e in effects if e[2] == "commitment"]


def test_a_booking_reaches_the_dashboard_as_a_promise_and_again_when_the_call_ends(effects):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    book(agent, appointment_type="clinic visit", day="tomorrow", time="6 PM")
    made = promises(effects)
    assert len(made) == 1
    assert (made[0]["kind"], made[0]["what"], made[0]["source"]) == ("appointment", "clinic visit", "tool")
    assert made[0]["dueText"] == "6 PM tomorrow" and made[0]["dueAt"].endswith("T18:00+05:30")

    # The agent then tells the caller, which is not a second promise.
    agent.call_line("assistant", "Your appointment has been confirmed for 6 PM tomorrow.")
    assert len(promises(effects)) == 1

    caller_speaks(agent)
    end_call(agent, effects)
    ended = next(e[3] for e in effects if e[2] == "call_ended")
    assert ended["commitments"] == made and ended["phase"] == "Ended"


def test_a_callback_the_agent_promises_aloud_is_reported_on_any_agent(effects):
    """An agent that does not track its stage hears its promises all the same."""
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    agent.call_line("user", "I have to go, call me later.")
    agent.call_line("assistant", "I understand. Just to confirm, I will call you back at 6 PM.")
    made = promises(effects)
    assert [(p["kind"], p["assignee"], p["dueText"]) for p in made] == [("callback", "agent", "6 PM")]

    end_call(agent, effects)
    assert effects[-1][2] == "call_ended"
    assert effects[-1][3] == {"owner": "Kavita", "reason": "normal", "commitments": made}


def test_an_offer_is_reported_only_once_the_caller_has_agreed(effects):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    offer = "I will escalate this to the clinic team for you. Is that what you would like me to do?"
    agent.call_line("assistant", offer)
    agent.call_line("user", "No, that's not what I was looking for.")
    assert promises(effects) == []

    agent.call_line("assistant", offer)
    agent.call_line("user", "Yes, please.")
    assert [(p["kind"], p["assignee"]) for p in promises(effects)] == [("follow_up", "clinic team")]


def test_a_call_with_no_promise_ends_as_it_always_did(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    agent.call_line("assistant", "How is Bruno doing today?")
    agent.call_line("user", "He is fine.")
    end_call(agent, effects)
    assert effects[-1] == ("event", "outbound", "call_ended", {"owner": "Kavita", "reason": "normal"})


def test_a_promise_that_cannot_be_reported_does_not_disturb_the_call(effects, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("dashboard unreachable")

    monkeypatch.setattr(agent_runtime, "fire_event", broken)
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    answer = book(agent, appointment_type="clinic visit", day="tomorrow", time="6 PM")
    assert answer.startswith("BOOKED:")
    agent.call_line("assistant", "I will call you back at 6 PM.")
    assert len(agent.commitments.all) == 2  # still known, and sent again with call_ended


# ── Identity lookup ───────────────────────────────────────────────────────────

RECORD = (
    "CUSTOMER RECORD ON FILE (the person you are calling).\n"
    "- Owner name: Mrs. Kavita Sharma\n- Pet name: Bruno\n"
    "- Last service / appointment type: Grooming\n- City: Bengaluru"
)


@pytest.fixture
def customer_db(monkeypatch):
    records = {"9876543210": RECORD}
    db = types.SimpleNamespace(
        get_user_context=lambda identifier: records.get(str(identifier), ""),
        owner_first_name=lambda context: "Kavita" if context else "",
    )
    monkeypatch.setattr(agent_runtime, "_customer_db", lambda: db)
    return records


def test_lookup_customer_grounds_the_rest_of_the_call_in_the_record(effects, customer_db, monkeypatch, tmp_path):
    agent = agent_runtime.ConfiguredAgent(INBOUND, INBOUND.build_instructions(), "hello")
    updated = []

    async def record_update(instructions):
        updated.append(instructions)

    monkeypatch.setattr(agent, "update_instructions", record_update)
    result = asyncio.run(tool(agent, "lookup_customer")(mobile_number="9876543210"))

    assert result == (
        "MATCH FOUND. Read the following details back to the caller in one short, "
        "plain sentence and ask them to confirm it's correct before proceeding:\n" + RECORD
    )
    assert updated == [agent_inbound.build_instructions(RECORD, "Kavita")]
    assert agent.owner_name == "Kavita"
    assert agent.goodbye_text() == "Thank you for calling Vetic, Kavita. Take care. Goodbye."
    written = json.loads((tmp_path / "dashboard_state.json").read_text(encoding="utf-8"))
    assert written["identified"] is True and written["phase"] == "Listening"
    assert (written["owner"], written["pet"], written["service"], written["city"]) == (
        "Mrs. Kavita Sharma", "Bruno", "Grooming", "Bengaluru",
    )


def test_lookup_customer_without_a_match_tells_the_llm_what_to_do(effects, customer_db):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    result = asyncio.run(tool(agent, "lookup_customer")(mobile_number="0000000000"))
    assert result == (
        "NO MATCH: No customer record was found for this mobile number. "
        "Ask the caller to repeat their mobile number once. "
        "If this was already the second attempt, apologize, proceed without "
        "personalization, and note that manual account verification may be "
        "needed, then move on to asking how you can help them."
    )
    assert agent.owner_name == ""


def test_use_caller_id_falls_back_when_the_call_has_no_phone_number(effects, customer_db):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    result = asyncio.run(tool(agent, "use_caller_id")())
    assert result == (
        "CALLER ID UNAVAILABLE: The phone number for this call could not be "
        "detected automatically (this can happen on non-phone calls). "
        "Ask the caller to state their registered mobile number instead."
    )


def test_use_caller_id_looks_up_the_sip_number(effects, customer_db, monkeypatch):
    caller = types.SimpleNamespace(attributes={"sip.phoneNumber": "9876543210"})
    job = types.SimpleNamespace(room=types.SimpleNamespace(name=ROOM, remote_participants={"p": caller}))
    monkeypatch.setattr(agent_runtime, "get_job_context", lambda: job)
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")

    async def no_update(instructions):
        return None

    monkeypatch.setattr(agent, "update_instructions", no_update)
    result = asyncio.run(tool(agent, "use_caller_id")())
    assert result.startswith("MATCH FOUND.")
    assert agent.owner_name == "Kavita"


# ── Who an outbound call is for ───────────────────────────────────────────────

def job_ctx(metadata=None):
    return types.SimpleNamespace(job=types.SimpleNamespace(metadata=metadata))


def test_customer_identifier_comes_from_job_metadata_then_env_file_then_default(monkeypatch, tmp_path):
    monkeypatch.delenv("TEST_CALL_IDENTIFIER", raising=False)
    assert agent_runtime.resolve_customer_identifier(job_ctx()) == "352027"
    monkeypatch.setenv("TEST_CALL_IDENTIFIER", "111")
    assert agent_runtime.resolve_customer_identifier(job_ctx()) == "111"
    (tmp_path / ".env").write_text("TEST_CALL_IDENTIFIER=222\n", encoding="utf-8")
    assert agent_runtime.resolve_customer_identifier(job_ctx()) == "222"
    assert agent_runtime.resolve_customer_identifier(job_ctx('{"customer": "9876543210"}')) == "9876543210"
    assert agent_runtime.resolve_customer_identifier(job_ctx("not json")) == "222"


# ── Which definition a call runs ──────────────────────────────────────────────

def dashboard(status=200, body=None):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body or "")

    return httpx.MockTransport(handler), seen


def resolve(key, **kwargs):
    return asyncio.run(definition_loader.resolve_definition(key, **kwargs))


def test_without_a_key_the_builtin_definition_runs_and_nothing_is_fetched():
    transport, seen = dashboard(200, {"version": 3, "definition": OUTBOUND.to_dict()})
    resolved = resolve("vetic_outbound", builtin=OUTBOUND, transport=transport)
    assert resolved.definition is OUTBOUND
    assert (resolved.source, resolved.version) == ("builtin", None)
    assert resolved.sha256 == OUTBOUND.content_hash()
    assert seen == []


def test_a_published_definition_wins(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    monkeypatch.setenv("MERIDIAN_API_URL", "http://dashboard.test")
    published = OUTBOUND.to_dict()
    published["llm_model"] = "gpt-4o"
    transport, seen = dashboard(200, {"version": 7, "definition": published})

    resolved = resolve("vetic_outbound", builtin=OUTBOUND, transport=transport)

    assert (resolved.source, resolved.version) == ("dashboard", 7)
    assert resolved.definition.llm_model == "gpt-4o"
    assert resolved.definition.prompt == OUTBOUND.prompt
    assert resolved.sha256 != OUTBOUND.content_hash()
    assert str(seen[0].url) == "http://dashboard.test/api/agent/definitions/vetic_outbound"
    assert seen[0].headers["x-api-key"] == "mrd_test"


@pytest.mark.parametrize("status, body", [
    (404, {"error": "not found"}),
    (401, {"error": "unauthenticated"}),
    (403, {"error": "api key lacks required scope"}),
    (500, "boom"),
    (200, "not json"),
    (200, {"version": 1}),
    (200, {"version": 1, "definition": {"key": "vetic_outbound"}}),
    (200, {"version": 1, "definition": dict(INBOUND.to_dict())}),
])
def test_anything_unusable_from_the_dashboard_falls_back_to_the_builtin(monkeypatch, status, body):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    transport, _ = dashboard(status, body)
    resolved = resolve("vetic_outbound", builtin=OUTBOUND, transport=transport)
    assert resolved.definition is OUTBOUND and resolved.source == "builtin"


def test_an_unreachable_dashboard_falls_back_to_the_builtin(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")

    def handler(request):
        raise httpx.ConnectError("refused")

    resolved = resolve("vetic_inbound", builtin=INBOUND, transport=httpx.MockTransport(handler))
    assert resolved.definition is INBOUND and resolved.source == "builtin"


def test_agent_definitions_local_ignores_the_dashboard(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    monkeypatch.setenv("AGENT_DEFINITIONS", "local")
    transport, seen = dashboard(200, {"version": 7, "definition": OUTBOUND.to_dict()})
    resolved = resolve("vetic_outbound", builtin=OUTBOUND, transport=transport)
    assert resolved.source == "builtin" and seen == []


def test_builtins_are_found_by_key_and_unknown_agents_are_an_error():
    assert resolve("vetic_inbound").definition == INBOUND
    assert resolve("vetic_outbound").definition == OUTBOUND
    with pytest.raises(LookupError):
        resolve("nobody_home")


def test_an_agent_that_only_exists_on_the_dashboard_can_run(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    sales = OUTBOUND.to_dict()
    sales.update(key="acme_sales", name="Acme sales")
    transport, _ = dashboard(200, {"version": 1, "definition": sales})
    resolved = resolve("acme_sales", transport=transport)
    assert resolved.definition.key == "acme_sales" and resolved.source == "dashboard"


def test_the_job_names_the_agent_for_the_shared_worker(monkeypatch):
    assert definition_loader.agent_key_for_job(job_ctx('{"agent": "vetic_inbound"}')) == "vetic_inbound"
    with pytest.raises(LookupError):
        definition_loader.agent_key_for_job(job_ctx())
    monkeypatch.setenv("AGENT_KEY", "vetic_outbound")
    assert definition_loader.agent_key_for_job(job_ctx()) == "vetic_outbound"
    assert definition_loader.agent_key_for_job(job_ctx("garbage")) == "vetic_outbound"


def test_call_events_say_which_definition_ran():
    resolved = resolve("vetic_outbound", builtin=OUTBOUND)
    assert agent_runtime.definition_info(resolved) == {
        "key": "vetic_outbound", "source": "builtin", "version": None, "sha256": OUTBOUND.content_hash(),
    }


# ── A whole call, with a fake LiveKit session ─────────────────────────────────

class FakeAgentSession:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.handlers = {}
        self.said = []
        self.started_with = None
        FakeAgentSession.instances.append(self)

    def on(self, event, handler=None):
        if handler is not None:
            self.handlers[event] = handler
            return handler

        def register(fn):
            self.handlers[event] = fn
            return fn

        return register

    async def start(self, **kwargs):
        self.started_with = kwargs

    def say(self, text, allow_interruptions=True):
        self.said.append(text)

        class Handle:
            async def wait_for_playout(self):
                return None

        return Handle()


def run_fake_call(monkeypatch, definition, events, *, mcp_servers=()):
    """Runs run_call up to the spoken greeting and returns (session, agent,
    shutdown callbacks)."""
    from livekit.plugins import sarvam

    FakeAgentSession.instances.clear()
    shutdown = []
    ctx = types.SimpleNamespace(
        room=types.SimpleNamespace(name=ROOM, connection_state="DISCONNECTED", remote_participants={}),
        job=types.SimpleNamespace(metadata='{"customer": "9876543210"}'),
        add_shutdown_callback=shutdown.append,
    )

    async def fake_mcp():
        return list(mcp_servers)

    monkeypatch.setattr(agent_runtime, "AgentSession", FakeAgentSession)
    monkeypatch.setattr(agent_runtime, "build_turn_handling", agent_runtime.turn_handling_spec)
    monkeypatch.setattr(agent_runtime, "load_mcp_servers", fake_mcp)
    monkeypatch.setattr(agent_runtime, "fire_event",
                        lambda call_id, direction, event_type, payload=None: events.append(
                            (call_id, direction, event_type, dict(payload or {}))))
    monkeypatch.setattr(sarvam.TTS, "prewarm", lambda self: None)

    async def scenario():
        resolved = await definition_loader.resolve_definition(definition.key, builtin=definition)
        await agent_runtime.run_call(ctx, resolved)
        await asyncio.sleep(0.5)  # the greeting is spoken 0.3s after the session starts

    asyncio.run(scenario())
    session = FakeAgentSession.instances[0]
    return session, session.started_with["agent"], shutdown


EXPECTED_HANDLERS = {
    "metrics_collected", "user_state_changed", "agent_state_changed",
    "conversation_item_added", "user_input_transcribed", "agent_false_interruption",
    "error",
}


def test_an_outbound_call_is_set_up_from_its_definition(monkeypatch, customer_db):
    events = []
    session, agent, shutdown = run_fake_call(monkeypatch, OUTBOUND, events)

    assert events == [(ROOM, "outbound", "call_started", {
        "owner": "Kavita",
        "rawUserContext": RECORD,
        "agentDefinition": {
            "key": "vetic_outbound", "source": "builtin", "version": None, "sha256": OUTBOUND.content_hash(),
        },
    })]
    assert session.kwargs == {"turn_handling": agent_runtime.turn_handling_spec(OUTBOUND)}
    assert set(session.handlers) == EXPECTED_HANDLERS
    assert agent.instructions == agent_outbound.build_instructions(RECORD, "Kavita")
    assert [t.info.name for t in agent.tools] == [
        "book_appointment", "end_call", "search_knowledge_base",
    ]
    assert agent._dashboard_state["identified"] is True and agent._dashboard_state["pet"] == "Bruno"
    assert session.started_with["room"].name == ROOM
    assert session.said == ["Good morning, am I speaking with Kavita? This is Aarya calling from Vetic."]

    # The caller hangs up first: the shutdown fallback reports it, once.
    assert len(shutdown) == 1
    asyncio.run(shutdown[0]())
    asyncio.run(shutdown[0]())
    assert len(events) == 2
    _, direction, event_type, payload = events[1]
    assert (direction, event_type) == ("outbound", "call_ended")
    assert payload["reason"] == "caller_disconnected" and payload["phase"] == "Ended"
    assert payload["owner"] == "Mrs. Kavita Sharma"
    # The calling page is told too, or it would show the call as still going.
    written = json.loads(open(os.environ["OUTBOUND_DASHBOARD_STATE_PATH"], encoding="utf-8").read())
    assert written["active"] is False and written["phase"] == "Ended"


def test_an_inbound_call_is_set_up_from_its_definition(monkeypatch, customer_db):
    events = []
    session, agent, shutdown = run_fake_call(monkeypatch, INBOUND, events)

    assert events == [(ROOM, "inbound", "call_started", {
        "agentDefinition": {
            "key": "vetic_inbound", "source": "builtin", "version": None, "sha256": INBOUND.content_hash(),
        },
    })]
    assert session.kwargs == {"turn_handling": agent_runtime.turn_handling_spec(INBOUND)}
    assert set(session.handlers) == EXPECTED_HANDLERS
    assert agent.instructions == agent_inbound.build_instructions()
    assert [t.info.name for t in agent.tools] == [
        "book_appointment", "end_call", "lookup_customer",
        "search_knowledge_base", "use_caller_id",
    ]
    assert session.said == ["Hello! Good morning, this is Aarya from Vetic Pet Care. How can I help you today?"]

    asyncio.run(shutdown[0]())
    _, direction, event_type, payload = events[1]
    assert (direction, event_type) == ("inbound", "call_ended")
    assert payload["active"] is False and payload["phase"] == "Ended"
    assert payload["reason"] == "caller_disconnected"
    assert len(events) == 2
    written = json.loads(open(os.environ["DASHBOARD_STATE_PATH"], encoding="utf-8").read())
    assert written["active"] is False and written["phase"] == "Ended"


def test_mcp_connections_are_passed_to_the_session_only_when_there_are_some(monkeypatch, customer_db):
    server = object()
    session, _, _ = run_fake_call(monkeypatch, OUTBOUND, [], mcp_servers=[server])
    assert session.kwargs["mcp_servers"] == [server]


def test_entrypoints_can_be_handed_to_a_job_process():
    """LiveKit passes the entrypoint to another process by reference."""
    import pickle

    import agent_worker

    for module in (agent_outbound, agent_inbound, agent_worker):
        assert pickle.loads(pickle.dumps(module.entrypoint)) is module.entrypoint


def test_spoken_lines_are_sent_to_the_dashboard_in_order(monkeypatch, customer_db):
    events = []
    session, _, _ = run_fake_call(monkeypatch, INBOUND, events)
    on_item = session.handlers["conversation_item_added"]

    def item(role, text):
        return types.SimpleNamespace(item=types.SimpleNamespace(role=role, text_content=text))

    on_item(item("assistant", "Hello, how can I help?"))
    on_item(item("user", "My number is 9876543210."))
    on_item(item("system", "not spoken"))
    on_item(item("assistant", None))
    on_item(item("assistant", "Thank you."))

    lines = [(kind, payload) for _, _, kind, payload in events if kind == "transcript"]
    assert lines == [
        ("transcript", {"seq": 0, "role": "assistant", "text": "Hello, how can I help?"}),
        ("transcript", {"seq": 1, "role": "user", "text": "My number is 9876543210."}),
        ("transcript", {"seq": 2, "role": "assistant", "text": "Thank you."}),
    ]
    assert all(call_id == ROOM and direction == "inbound" for call_id, direction, kind, _ in events if kind == "transcript")


# ── Stages worked out in code ─────────────────────────────────────────────────

def test_an_outbound_call_shows_its_stages_without_the_model_reporting_them(effects, tmp_path):
    """No report_dashboard_state: the calling page follows what is said, and
    the category comes from a request beside the call."""
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    assert "report_dashboard_state" not in [t.info.name for t in agent.tools]
    asked = []

    def ask(table, lines):
        asked.append(list(lines))
        return CUT if any("cut" in line for line in lines) else ""

    agent.category_finder._ask = ask

    async def call():
        agent.call_line("assistant", "Good morning, am I speaking with Kavita?")
        agent.call_line("user", "Yes, speaking.")  # before the story: not sent
        agent.call_line("assistant", "The reason I'm reaching out is your grooming visit. Could you share what happened?")
        agent.call_line("user", "Bruno came back with a cut on his ear.")
        await agent.category_finder._running
        agent.call_line("assistant", "I understand how upsetting that must be.")
        agent.call_line("assistant", "I'm so sorry. I would like to offer a free OPD with a senior vet.")

    asyncio.run(call())
    assert asked == [["Yes, speaking.", "Bruno came back with a cut on his ear."]]
    phases = [e[3]["phase"] for e in effects if e[2] == "phase_change"]
    assert phases == ["Listening", "Listening", "Resolution Lookup", "Offering Resolution"]
    written = outbound_state(tmp_path)
    assert written["phase"] == "Offering Resolution" and written["category"] == CUT
    assert written["resolution"] == "I would like to offer a free OPD with a senior vet."

    # A booking settles it.
    agent.booking.caller_spoke("Tomorrow at 6 PM works for me.")
    answer = asyncio.run(tool(agent, "book_appointment")("clinic visit", "tomorrow", "6 PM"))
    assert answer.startswith("BOOKED")
    assert outbound_state(tmp_path)["phase"] == "Wrapping Up"


def test_a_category_found_after_the_call_ended_is_still_added(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    agent.mark_dashboard_ended(reason="caller_disconnected")
    agent._category_found(CUT)
    written = outbound_state(tmp_path)
    assert written["phase"] == "Ended" and written["active"] is False and written["category"] == CUT


def test_an_inbound_call_asks_for_the_category_from_the_callers_first_line(effects):
    agent = agent_runtime.ConfiguredAgent(INBOUND, "prompt", "hello")
    asked = []
    agent.category_finder._ask = lambda table, lines: asked.append(list(lines)) or ""

    async def call():
        agent.call_line("user", "My dog has a rash after grooming.")
        await agent.category_finder._running

    asyncio.run(call())
    assert asked == [["My dog has a rash after grooming."]]


def test_a_definition_that_still_lists_the_reporting_tool_keeps_the_old_way(effects):
    agent = agent_runtime.ConfiguredAgent(REPORTING_OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    assert agent.category_finder is None
    agent.call_line("assistant", "Could you share what happened?")
    assert agent._dashboard_state["phase"] == "Introduction"
    assert not [e for e in effects if e[2] == "phase_change"]


def test_the_call_state_also_goes_out_through_the_call(effects, tmp_path, monkeypatch):
    """A calling page hosted apart from the agent cannot read the state file,
    so each write is also set on the agent's participant in the room."""
    sent = []
    monkeypatch.setattr(agent_runtime.room_feed, "publish", lambda room, name, value, log: sent.append((room.name, name, dict(value))))
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    agent.mark_dashboard_ended(reason="caller_disconnected")
    room, name, state = sent[-1]
    assert (room, name) == (ROOM, "meridian.call_state")
    assert state == outbound_state(tmp_path)  # the same thing the file holds
    assert state["phase"] == "Ended" and state["reason"] == "caller_disconnected"


def test_outside_a_call_the_state_is_only_written_to_the_file(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(agent_runtime.room_feed, "publish", lambda *a: sent.append(a))
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    agent.mark_dashboard_ended()
    assert sent == [] and outbound_state(tmp_path)["phase"] == "Ended"


# ── The knowledge base: loaded before the call, searched off the event loop ───
# Call web-call-fccb4f1f (2026-12-12): the first search of the call loaded the
# embedding model on the event loop and froze the call for 2 s.

REAL_OPEN_KNOWLEDGE = agent_runtime.open_knowledge_collection


class FakeCollection:
    def __init__(self, name):
        self.name = name
        self.queries = []

    def query(self, query_texts, n_results):
        self.queries.append(query_texts)
        return {"documents": [[f"{self.name} says hello"]]}


def fake_chromadb(monkeypatch, names, failing=()):
    opened = []

    class Client:
        def __init__(self, path):
            assert path == agent_runtime.KNOWLEDGE_DB_PATH

        def list_collections(self):
            return [types.SimpleNamespace(name=n) for n in names]

        def get_collection(self, name):
            opened.append(name)
            if name in failing:
                raise ValueError(f"no collection {name}")
            return FakeCollection(name)

    monkeypatch.setitem(sys.modules, "chromadb", types.SimpleNamespace(PersistentClient=Client))
    monkeypatch.setattr(agent_runtime, "open_knowledge_collection", REAL_OPEN_KNOWLEDGE)
    monkeypatch.setattr(agent_runtime, "_knowledge", {})
    return opened


def test_a_knowledge_collection_is_opened_once_per_process(monkeypatch):
    opened = fake_chromadb(monkeypatch, ["vetic_knowledge"])
    first = agent_runtime.open_knowledge_collection("vetic_knowledge", agent_runtime.logging.getLogger("t"))
    again = agent_runtime.open_knowledge_collection("vetic_knowledge", agent_runtime.logging.getLogger("t"))
    assert again is first and opened == ["vetic_knowledge"]


def test_a_collection_that_failed_to_open_is_tried_again(monkeypatch):
    opened = fake_chromadb(monkeypatch, [], failing=("vetic_knowledge",))
    log = agent_runtime.logging.getLogger("t")
    assert agent_runtime.open_knowledge_collection("vetic_knowledge", log) == (None, None)
    assert agent_runtime.open_knowledge_collection("vetic_knowledge", log) == (None, None)
    assert opened == ["vetic_knowledge", "vetic_knowledge"]


def test_prewarm_searches_every_collection_once_and_the_call_reuses_them(monkeypatch):
    opened = fake_chromadb(monkeypatch, ["vetic_knowledge", "vetic_faq"])
    agent_runtime.prewarm(None)
    assert opened == ["vetic_knowledge", "vetic_faq"]
    warmed = agent_runtime._knowledge["vetic_knowledge"][1]
    assert len(warmed.queries) == 1

    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita")
    assert agent._db_collection is warmed and opened == ["vetic_knowledge", "vetic_faq"]


def test_prewarm_goes_on_without_a_knowledge_base(monkeypatch):
    fake_chromadb(monkeypatch, ["vetic_knowledge", "broken"], failing=("broken",))
    assert agent_runtime.warm_knowledge(agent_runtime.logging.getLogger("t")) == ["vetic_knowledge"]


def test_a_knowledge_search_runs_off_the_event_loop(monkeypatch):
    import threading

    threads = []

    def search(collection, query, log):
        threads.append(threading.get_ident())
        return f"found {query}"

    monkeypatch.setattr(agent_runtime, "search_knowledge_base_impl", search)
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita")
    result = asyncio.run(tool(agent, "search_knowledge_base")(query="grooming price"))
    assert result == "found grooming price"
    assert threads and threads[0] != threading.get_ident()


def test_every_worker_keeps_one_prewarmed_process(monkeypatch):
    monkeypatch.delenv("AGENT_IDLE_PROCESSES", raising=False)
    options = agent_runtime.worker_options(agent_outbound.entrypoint, "vetic_outbound")
    assert options.agent_name == "vetic_outbound" and options.entrypoint_fnc is agent_outbound.entrypoint
    assert options.prewarm_fnc is agent_runtime.prewarm
    assert options.num_idle_processes == 1 and options.initialize_process_timeout == 60.0
    monkeypatch.setenv("AGENT_IDLE_PROCESSES", "0")
    assert agent_runtime.worker_options(agent_outbound.entrypoint, "vetic_outbound").num_idle_processes == 0


# ── Ending the call without the model ─────────────────────────────────────────
# Call web-call-0a59b616 (2026-12-12): Gemini blocked three replies in a row as
# PROHIBITED_CONTENT and the caller heard silence until they hung up.

BLOCKED = '{"block_reason":"PROHIBITED_CONTENT","block_reason_message":null,"safety_ratings":null}'


def model_error(message, *, recoverable=False, kind="llm_error"):
    return types.SimpleNamespace(error=types.SimpleNamespace(
        type=kind, recoverable=recoverable, error=RuntimeError(message)))


def on_model_error(agent, log, *events):
    async def run():
        session = FakeSession(log)
        tasks = [agent_runtime.end_call_on_model_error(agent, session, ev, agent_runtime.logging.getLogger("t"))
                 for ev in events]
        await asyncio.gather(*(t for t in tasks if t))
        return tasks
    return asyncio.run(run())


def test_a_blocked_reply_ends_the_call_with_the_fixed_line(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    on_model_error(agent, effects, model_error(BLOCKED))
    assert effects == [
        ("say", agent_runtime.MODEL_REFUSED_LINE),
        ("playout_done",),
        ("delete_room", ROOM),
        ("event", "outbound", "call_ended", {"owner": "Kavita", "reason": "model_refused"}),
    ]


def test_a_failed_model_request_ends_the_call_with_the_technical_line(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    on_model_error(agent, effects, model_error("500 internal error"))
    assert effects[0] == ("say", agent_runtime.MODEL_FAILED_LINE)
    assert effects[-1] == ("event", "outbound", "call_ended", {"owner": "Kavita", "reason": "model_error"})


def test_errors_the_model_recovers_from_or_from_other_parts_are_left_alone(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    tasks = on_model_error(
        agent, effects,
        model_error("503 high demand", recoverable=True),
        model_error("stt connection lost", kind="stt_error"),
        types.SimpleNamespace(error=None),
    )
    assert tasks == [None, None, None] and effects == []


def test_the_call_is_ended_once_however_many_replies_are_blocked(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    on_model_error(agent, effects, model_error(BLOCKED), model_error(BLOCKED), model_error(BLOCKED))
    assert [e for e in effects if e[0] == "say"] == [("say", agent_runtime.MODEL_REFUSED_LINE)]
    assert [e for e in effects if e[0] == "delete_room"] == [("delete_room", ROOM)]


def test_with_stage_tracking_a_blocked_reply_is_reported_before_the_line(effects, tmp_path):
    agent = agent_runtime.ConfiguredAgent(OUTBOUND, "prompt", "hello", "Kavita", user_context=RECORD)
    on_model_error(agent, effects, model_error(BLOCKED))
    event = effects[0]
    assert event[:3] == ("event", "outbound", "call_ended")
    assert event[3]["reason"] == "model_refused" and event[3]["phase"] == "Ended"
    assert effects[1] == ("say", agent_runtime.MODEL_REFUSED_LINE)
    assert outbound_state(tmp_path)["reason"] == "model_refused"


def test_only_a_safety_block_counts_as_a_refusal():
    assert agent_runtime.model_refused(RuntimeError(BLOCKED))
    assert not agent_runtime.model_refused(RuntimeError("500 internal error"))
    assert not agent_runtime.model_refused(None)


def test_an_abusive_caller_is_cut_off_with_the_short_line(effects):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    asyncio.run(tool(agent, "end_call")(ctx, abusive=True))
    assert effects == [
        ("say", agent_runtime.ABUSIVE_CALLER_LINE),
        ("playout_done",),
        ("delete_room", ROOM),
        ("event", "outbound", "call_ended", {"owner": "Kavita", "reason": "abusive_caller"}),
    ]


def test_a_booking_in_progress_does_not_keep_an_abusive_caller_on_the_line(effects, monkeypatch):
    agent = agent_runtime.ConfiguredAgent(PLAIN, "prompt", "hello", "Kavita")
    monkeypatch.setattr(agent.booking, "end_call_blocker", lambda: "Not yet. Confirm the booking first.")
    ctx = types.SimpleNamespace(session=FakeSession(effects))
    assert asyncio.run(tool(agent, "end_call")(ctx)) == "Not yet. Confirm the booking first."
    assert effects == []
    asyncio.run(tool(agent, "end_call")(ctx, abusive=True))
    assert effects[0] == ("say", agent_runtime.ABUSIVE_CALLER_LINE)


# ── What the agents are told ──────────────────────────────────────────────────

def test_both_agents_offer_the_video_consultation_before_the_free_clinic_visit():
    for module in (agent_inbound, agent_outbound):
        prompt = module.build_instructions("", "")
        for category in ("CATEGORY: Pet got a cut or injury during grooming session", "CATEGORY: Rash or allergy after grooming"):
            section = prompt[prompt.index(category):]
            section = section[:section.index("CATEGORY:", len(category))]
            video = section.index("Offer an online video consultation with a senior vet doctor")
            clinic = section.index("ONLY if they turn down the video consultation: offer a free OPD")
            assert video < clinic, (module.__name__, category)
        assert '"We do offer an online consultation with our senior vet doctor."' in prompt
        assert "Never offer the clinic visit first." in prompt


def test_both_agents_are_told_how_to_end_an_abusive_call():
    for module in (agent_inbound, agent_outbound):
        prompt = module.build_instructions("", "")
        assert "ABUSIVE CALLER RULE (CRITICAL)" in prompt
        assert "invoke end_call with abusive set to true" in prompt
