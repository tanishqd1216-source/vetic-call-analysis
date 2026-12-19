"""The one runtime that runs any agent from an AgentDefinition.

agent_outbound.py and agent_inbound.py used to be two ~950-line programs, each
with its own Agent subclass and call entrypoint. Both now hand their definition
to run_call() here. Adding an agent means writing a definition, not another
copy of this file.

Two behaviours differ between today's agents and are switched by the definition:

  customer_context  "preloaded": the customer record is loaded before the call
                    and is in the prompt from the start.
                    "lookup": the caller is unknown; the lookup tools fetch the
                    record mid-call and re-issue the prompt.
  ops_dashboard     Track the call's phase in a state file for the calling page's
                    Call Progress panel, and report the end of the call with that state
                    BEFORE the goodbye is spoken (without it, the end is
                    reported after the room is closed, with a short payload).

The LiveKit plugins are imported by the worker entry points, not here, so this
module can be imported and tested without the speech stack.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import time

from livekit.agents import JobContext, RunContext, WorkerOptions, function_tool, get_job_context, inference
from livekit.agents.voice import Agent, AgentSession

import room_feed
import runtime_paths
from agent_definition import AgentDefinition
from booking import BookingDesk
from call_guards import GUARDED_AGENTS, SENSITIVE_MARKERS, CallGuards
from call_stage import NOTED, StageReports, StageTracker, needs_reply, told_to_wait
from commitments import CommitmentLog
from stage_category import CategoryFinder

try:  # livekit-agents 1.9; without it a stage report is answered the old way
    from livekit.agents import ToolResult
except ImportError:  # pragma: no cover
    ToolResult = None
from agent_shared import (
    LATENCY_HEADER,
    build_llm,
    build_stt,
    build_tts,
    build_vad,
    delete_livekit_room,
    make_metrics_handler,
    search_knowledge_base_impl,
)
from event_reporter import fire_event
from integrations_loader import load_mcp_servers

# Keep strong references to background tasks to prevent garbage collection
background_tasks = set()

# Said, word for word, when the call has to end without the model. Call
# web-call-0a59b616 (2026-12-12): Gemini blocked three replies in a row as
# PROHIBITED_CONTENT and the caller heard silence until they hung up.
MODEL_REFUSED_LINE = "I'm sorry, I can't continue this conversation. I'm ending the call now. Goodbye."
MODEL_FAILED_LINE = "I'm sorry, I'm having a technical problem and can't continue this call right now. Goodbye."
# end_call(abusive=True), under the ABUSIVE CALLER RULE in agent_shared.py.
ABUSIVE_CALLER_LINE = "I'm ending this call now. Goodbye."

_REFUSAL_MARKS = ("PROHIBITED_CONTENT", "block_reason", "SAFETY", "content_filter")


def model_refused(error: BaseException | None) -> bool:
    """Whether a failed model request was the provider refusing to answer (a
    safety block) rather than the request failing."""
    return error is not None and any(mark in str(error) for mark in _REFUSAL_MARKS)


def end_call_on_model_error(agent, session, ev, log: logging.Logger):
    """AgentSession's "error" handler. A model request that failed for good
    ends the call with a fixed line; anything else is left to LiveKit. Returns
    the hang-up task, or None."""
    error = getattr(ev, "error", None)
    if getattr(error, "type", None) != "llm_error" or getattr(error, "recoverable", True):
        return None
    refused = model_refused(getattr(error, "error", None))
    log.warning("model %s, ending the call: %s", "refused to answer" if refused else "request failed",
                getattr(error, "error", None))
    task = asyncio.create_task(agent.hang_up(
        session,
        MODEL_REFUSED_LINE if refused else MODEL_FAILED_LINE,
        "model_refused" if refused else "model_error",
    ))
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task

# Used when a preloaded-context call does not say who it is for.
DEFAULT_TEST_CALL_IDENTIFIER = "352027"


def logger_for(definition: AgentDefinition) -> logging.Logger:
    """The two original agents logged as "vetic-agent" and "vetic-agent-inbound";
    keep those names so existing log filters still work."""
    log = logging.getLogger("vetic-agent" if definition.direction == "outbound" else "vetic-agent-inbound")
    log.setLevel(logging.INFO)
    return log


def latency_csv_for(definition: AgentDefinition) -> str:
    # Inbound and outbound write to separate files so their metrics are not interleaved.
    if definition.direction == "outbound":
        return runtime_paths.outbound_latency_csv()
    return runtime_paths.inbound_latency_csv()


# ── Customer record helpers ───────────────────────────────────────────────────

def _customer_db():
    """vetic_live_db loads its data source at import time, so it is imported by
    the worker entry points in the same place it always was; this just reuses it."""
    import vetic_live_db

    return vetic_live_db


def resolve_customer_identifier(ctx: JobContext | None = None) -> str:
    """Who a preloaded-context call is for. A dispatcher can name the customer in
    the job metadata ({"customer": "..."}); otherwise this is the test identifier
    the web console's settings panel writes to .env."""
    metadata = _job_metadata(ctx)
    if metadata.get("customer"):
        return str(metadata["customer"])

    # Read the .env file directly from disk to bypass any os.environ caching issues
    from dotenv import dotenv_values

    live_config = dotenv_values(runtime_paths.env_file())
    return (
        live_config.get("TEST_CALL_IDENTIFIER")
        or os.environ.get("TEST_CALL_IDENTIFIER", DEFAULT_TEST_CALL_IDENTIFIER)
    )


def _job_metadata(ctx: JobContext | None) -> dict:
    raw = getattr(getattr(ctx, "job", None), "metadata", None) if ctx is not None else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def resolve_caller_phone_number() -> str:
    """Best-effort resolution of the inbound SIP caller's phone number from the LiveKit
    room's participant attributes, for callers who say "use the number I'm calling
    from" instead of speaking their mobile number aloud. LiveKit SIP participants carry
    their caller ID / trunk-dialed number as room-participant attributes
    ("sip.phoneNumber" for the caller, "sip.trunkPhoneNumber" for the number dialed).
    Returns "" if this isn't a SIP call (e.g. a browser test call via webcall.html) or
    the attribute isn't present, so callers should fall back to asking for the number."""
    try:
        room = get_job_context().room
    except Exception:
        return ""
    for participant in room.remote_participants.values():
        attrs = getattr(participant, "attributes", None) or {}
        number = attrs.get("sip.phoneNumber") or attrs.get("sip.trunkPhoneNumber")
        if number:
            return number
    return ""


# ── Live ops-dashboard state ───────────────────────────────────────────────────
# One-way telemetry only: the running agent writes its current call state here on
# every meaningful transition, and webcall_server.py's /api/inbound/state endpoint
# reads this same file to serve the live inbound dashboard. Nothing ever reads this
# file back into the agent, so the dashboard cannot influence the conversation.

_CONTEXT_FIELD_MAP = {
    "Owner name": "owner",
    "Pet name": "pet",
    "Last service / appointment type": "service",
    "Last appointment date": "date",
    "Clinic": "clinic",
    "City": "city",
}


def parse_context_fields(user_context: str) -> dict:
    """Pulls the labelled fields out of vetic_db.get_user_context()'s formatted string
    (e.g. "- Owner name: Kavita") into a flat dict for the dashboard's Information Section."""
    fields = {v: "" for v in _CONTEXT_FIELD_MAP.values()}
    for line in (user_context or "").split("\n"):
        if line.startswith("- "):
            label, _, val = line[2:].partition(":")
            key = _CONTEXT_FIELD_MAP.get(label.strip())
            if key:
                fields[key] = val.strip()
    return fields


def _has_words(chunk) -> bool:
    """Whether a piece of the model's streamed reply carries words to speak."""
    if isinstance(chunk, str):
        return bool(chunk.strip())
    content = getattr(getattr(chunk, "delta", None), "content", None)
    return bool(content and content.strip())


def _chunk_text(chunk) -> str:
    """The words in a piece of the model's streamed reply, if any."""
    if isinstance(chunk, str):
        return chunk
    return getattr(getattr(chunk, "delta", None), "content", None) or ""


def _told_to_wait(chat_ctx) -> bool:
    """Whether the reply about to be written answers a stage report that asked
    for the category after the agent had already spoken this turn (the tool
    answers that end the conversation so far say so). Such a reply counts as
    having spoken."""
    for item in reversed(getattr(chat_ctx, "items", None) or []):
        if getattr(item, "type", "") != "function_call_output":
            return False
        if told_to_wait(str(getattr(item, "output", ""))):
            return True
    return False


def write_dashboard_state(state: dict, log: logging.Logger, direction: str = "inbound") -> None:
    try:
        path = runtime_paths.dashboard_state(direction)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp_path, path)  # atomic swap, no partial reads
    except Exception as e:
        log.warning("failed to write dashboard state: %s", e)


KNOWLEDGE_DB_PATH = os.path.join(os.path.dirname(__file__), "knowledge_db")

# Collections already opened in this process, by name. Opening ChromaDB and the
# first search of a collection (which loads its embedding model) cost about 2.5 s
# and 2 s on the agent's PC, and both used to happen on the agent's event loop
# during a call: the caller heard 8.6 s of silence on call web-call-fccb4f1f
# (2026-12-12), 2 s of it the event loop frozen loading the model. prewarm()
# now pays that in the job process before the call; the call reuses the result.
_knowledge: dict[str, tuple] = {}


def open_knowledge_collection(name: str, log: logging.Logger):
    """The ChromaDB collection behind search_knowledge_base. Every agent shares
    the knowledge_db directory next to this file, read-only. A collection is
    opened once per process; a failed open is tried again on the next call."""
    if name in _knowledge:
        return _knowledge[name]
    try:
        import chromadb

        client = chromadb.PersistentClient(path=KNOWLEDGE_DB_PATH)
        opened = (client, client.get_collection(name))
    except Exception as e:
        log.warning(f"Failed to connect to ChromaDB: {e}")
        return None, None
    _knowledge[name] = opened
    return opened


def warm_knowledge(log: logging.Logger) -> list[str]:
    """Open every knowledge collection and search each once, so ChromaDB and
    the embedding model are loaded before a call needs them. Returns the names
    of the collections that are ready."""
    try:
        import chromadb

        listed = chromadb.PersistentClient(path=KNOWLEDGE_DB_PATH).list_collections()
    except Exception as e:
        log.warning("knowledge base not prewarmed: %s", e)
        return []
    ready = []
    for entry in listed:
        name = entry if isinstance(entry, str) else entry.name
        _, collection = open_knowledge_collection(name, log)
        if collection is None:
            continue
        try:
            collection.query(query_texts=["opening hours"], n_results=1)
        except Exception as e:
            log.warning("knowledge collection %s not prewarmed: %s", name, e)
            continue
        ready.append(name)
    return ready


def prewarm(proc) -> None:
    """LiveKit's prewarm_fnc: runs in each job process before it takes a call."""
    log = logging.getLogger("vetic-agent")
    started = time.perf_counter()
    ready = warm_knowledge(log)
    log.info("knowledge base prewarmed (%s) in %.1fs", ", ".join(ready) or "nothing", time.perf_counter() - started)


def worker_options(entrypoint, agent_name: str) -> WorkerOptions:
    """The WorkerOptions every agent process starts with. One job process is
    kept ready and prewarmed (dev mode keeps none by default, so every call used
    to start a fresh process and load the knowledge base mid-call); change it
    with AGENT_IDLE_PROCESSES. Prewarming takes a few seconds, hence the longer
    initialise timeout (LiveKit's default is 10 s)."""
    return WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=agent_name,
        prewarm_fnc=prewarm,
        num_idle_processes=int(os.getenv("AGENT_IDLE_PROCESSES", "1")),
        initialize_process_timeout=60.0,
    )


# ── Session settings ──────────────────────────────────────────────────────────

def turn_handling_spec(definition: AgentDefinition) -> dict:
    """AgentSession's turn_handling, with the turn detector described by its
    constructor arguments rather than built, so it can be inspected in tests.

    Rationale for the values the Vetic agents use (measured against real calls):
     - preemptive_tts: TTS used to start only AFTER the user's turn was confirmed,
       even though preemptive LLM generation (on by default) already lets the LLM
       start before that. This lets the TTS's ~0.5s time-to-first-byte overlap the
       end-of-utterance wait instead of always paying it serially after.
     - endpointing max_delay: the streaming-turn-detector default is 2.5s. Turns
       where the model wasn't confident the caller had finished ride the full
       ceiling. Outbound uses 1.5s, trading a bit more interruption risk for
       speed -- raise it first if callers start getting cut off mid-sentence.
     - turn detector unlikely_threshold: the endpointing delay is BINARY, not a
       gradient -- confident turns get min_delay (0.3s), anything the model isn't
       confident about jumps straight to max_delay. The stock English threshold is
       0.56, and almost every real outbound turn landed just under it, so nearly
       EVERY turn hit the slow path. 0.40 lets more real speech count as
       "confidently done". Raise it back toward 0.56 if the agent starts
       responding while callers are still mid-sentence.
     - interruption min_words=0: min_words>0 blocks the agent from even PAUSING
       until STT has produced a real word, which measured ~1.9s from the caller
       starting to talk to the agent stopping. With 0 the agent pauses fast on VAD
       alone and relies on the framework's false-interruption resume to continue
       if no real words follow. Noise/echo defense lives at the Sarvam layer
       (SARVAM_INTERRUPT_MIN_SPEECH_FRAMES), not in delaying the pause.
    """
    t = definition.turn_taking
    detector_kwargs = {}
    if t.turn_detector_unlikely_threshold:
        detector_kwargs["unlikely_threshold"] = dict(t.turn_detector_unlikely_threshold)
    return {
        "turn_detector_kwargs": detector_kwargs,
        "preemptive_generation": {"preemptive_tts": t.preemptive_tts},
        "endpointing": {"max_delay": t.endpointing_max_delay},
        "interruption": {"min_duration": t.interruption_min_duration, "min_words": t.interruption_min_words},
    }


def build_turn_handling(definition: AgentDefinition) -> dict:
    # NOTE: a raw VAD object is NOT a valid turn_detection value. The framework
    # duck-types it as a semantic turn-detector and breaks audio forwarding on the
    # first caller frame. The real VAD is configured on the Agent (build_vad()).
    spec = turn_handling_spec(definition)
    return {
        "turn_detection": inference.TurnDetector(**spec["turn_detector_kwargs"]),
        "preemptive_generation": spec["preemptive_generation"],
        "endpointing": spec["endpointing"],
        "interruption": spec["interruption"],
    }


def definition_info(resolved) -> dict:
    """Which definition ran this call, for the dashboard's audit trail."""
    return {
        "key": resolved.definition.key,
        "source": resolved.source,
        "version": resolved.version,
        "sha256": resolved.sha256,
    }


# ── The agent ─────────────────────────────────────────────────────────────────

class ConfiguredAgent(Agent):
    silence_end: bool = False  # Set to True when call ends due to user silence/no response
    hanging_up: bool = False  # Set by hang_up(), so the call is ended only once
    call_ended_reported: bool = False  # Guards the shutdown-callback fallback in run_call from
    # double-firing call_ended when end_call/silence_watcher already reported it themselves.

    def __init__(self, definition: AgentDefinition, instructions: str, greeting: str, owner_name: str = "",
                 user_context: str = "") -> None:
        self.definition = definition
        self._log = logger_for(definition)
        super().__init__(
            vad=build_vad(),
            allow_interruptions=True,
            min_consecutive_speech_delay=0.1,
            instructions=instructions,
            stt=build_stt(
                prompt=definition.stt.prompt,
                model=definition.stt.model,
                language=definition.stt.language,
            ),
            llm=build_llm(definition.llm_model),
            tts=build_tts(
                language=definition.tts.language,
                model=definition.tts.model,
                speaker=definition.tts.speaker,
                sample_rate=definition.tts.sample_rate,
                codec=definition.tts.codec,
            ),
            tools=self._build_tools(),
        )
        self._greeting = greeting
        # With customer_context "lookup" this stays empty until a lookup tool
        # resolves a record.
        self._owner_name = owner_name if definition.customer_context == "preloaded" else ""
        self._user_context = ""
        self._lookup_attempts = 0
        self.stage_reports = StageReports()  # what report_dashboard_state answers (see call_stage.py)
        self._spoke_this_reply = False  # whether the reply being written has words in it yet (see llm_node)
        # This call's bookings (see booking.py). Used by book_appointment, and by
        # end_call so a call does not end with a booking half done.
        self.booking = BookingDesk()
        self._heard_agent_lines: set[str] = set()  # ids of the agent's lines the booking desk has heard
        # Department agents: end_call waits for the answer to a question the
        # agent just asked, and lookup_customer takes only a number the caller
        # said (see call_guards.py).
        self.guards = CallGuards(enabled=definition.key in GUARDED_AGENTS,
                                 sensitive_marker=SENSITIVE_MARKERS.get(definition.key, ""))
        # What the agent promises on this call (see commitments.py): each promise
        # is sent to the dashboard, which keeps it until someone has done it.
        self.commitments = CommitmentLog()

        self._dashboard_state: dict | None = None
        # The call's stage is worked out in code (call_stage.StageTracker) and its
        # category found beside the call (stage_category.py), so no model request
        # stands between the customer and a reply. A definition that still lists
        # report_dashboard_state keeps the old way: the model reports its stage.
        self._stages_in_code = definition.ops_dashboard and "report_dashboard_state" not in definition.tools
        self.stages = StageTracker()
        self.category_finder = CategoryFinder(definition.prompt.call_flow, self._category_found, self._log)             if self._stages_in_code else None
        if definition.ops_dashboard:
            # Live ops-dashboard state — reset fresh for every new call (this is a new
            # instance per room), and written out immediately so the dashboard doesn't
            # show a stale state left over from whatever call preceded this one.
            self._dashboard_state = {
                "active": True,
                "identified": False,
                "phase": "Introduction",
                "category": "",
                "resolution": "",
                "owner": "", "pet": "", "service": "", "date": "", "clinic": "", "city": "",
                "updated_at": datetime.datetime.now().isoformat(),
            }
            if user_context and definition.customer_context == "preloaded":
                # The customer is known before the call starts, so their record
                # is on the calling page from the first moment.
                self._dashboard_state.update({"identified": True, **parse_context_fields(user_context)})
            self._write_dashboard_state()

        # Initialize knowledge base for dynamic tool search
        self._chroma_client, self._db_collection = open_knowledge_collection(
            definition.knowledge_collection, self._log
        )

    async def on_enter(self) -> None:
        pass  # The greeting is triggered manually in run_call

    async def llm_node(self, chat_ctx, tools, model_settings):
        """The model's reply, unchanged. It only notes whether the reply has
        words in it yet, which report_dashboard_state needs to know: a report
        made after the agent has spoken must not send the model round again."""
        self._spoke_this_reply = _told_to_wait(chat_ctx)
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            if not self._spoke_this_reply and _has_words(chunk):
                self._spoke_this_reply = True
            self.guards.agent_spoke(_chunk_text(chunk))
            yield chunk

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        # The booking desk hears the call. First what the agent has said since
        # the caller last spoke (the times it offered), then what the caller
        # said: it books only a time the caller said or agreed to, and a call
        # may not end in the turn an appointment was booked.
        for item in getattr(turn_ctx, "items", None) or []:
            if getattr(item, "role", None) != "assistant" or item.id in self._heard_agent_lines:
                continue
            self._heard_agent_lines.add(item.id)
            self.booking.agent_spoke(getattr(item, "text_content", None) or "")
        self.booking.caller_spoke(getattr(new_message, "text_content", None) or "")
        self.guards.caller_spoke(getattr(new_message, "text_content", None) or "")

    def call_line(self, role: str, text: str) -> None:
        """A line said on the call, as the session records it. Notes what the
        agent promises in it; and for an agent that tracks its stage, moves the
        stage on and gives customer lines to the category finder."""
        if not text:
            return
        try:
            heard = self.commitments.agent_spoke if role == "assistant" else self.commitments.caller_spoke
            self.record_commitments(heard(text))
        except Exception as e:  # never in the way of the call
            self._log.warning("could not note a promise: %s", e)
        if not self._stages_in_code:
            return
        if role == "assistant":
            if self.stages.agent_said(text):
                self._publish_stage()
        elif role == "user":
            # An inbound caller says their concern in reply to the greeting; an
            # outbound customer only once the agent has asked about it.
            look = self.definition.direction == "inbound" or self.stages.phase != "Introduction"
            self.category_finder.heard(text, look=look)

    def record_commitments(self, found: list) -> None:
        """Send promises made on this call to the dashboard, one event each."""
        for commitment in found:
            self._log.info(
                "promise: %s, %s, due %s (%s)", commitment.kind, commitment.what,
                commitment.due_at or "not said", commitment.source,
            )
            try:
                fire_event(get_job_context().room.name, self.definition.direction, "commitment", commitment.payload())
            except Exception as e:
                self._log.warning("could not report a promise: %s", e)

    def ended_payload(self, payload: dict) -> dict:
        """What call_ended carries: `payload`, and every promise made so far.
        Each promise was already sent when it was made; an event can be lost,
        and this is the dashboard's second chance to hear of it."""
        made = [commitment.payload() for commitment in self.commitments.all]
        return {**payload, "commitments": made} if made else payload

    def _category_found(self, category: str) -> None:
        self._log.info("call category: %s", category)
        self.stages.category_found(category)
        self._publish_stage()

    def _publish_stage(self) -> None:
        """Put the worked-out stage on the calling page and the dashboard.
        After the call has ended only a late category is added."""
        state = self._dashboard_state
        if state is None:
            return
        if state.get("active", True):
            state["phase"] = self.stages.phase
        if self.stages.category:
            state["category"] = self.stages.category
        if self.stages.resolution:
            state["resolution"] = self.stages.resolution
        state["updated_at"] = datetime.datetime.now().isoformat()
        self._log.info("call stage: %s (category=%r)", state["phase"], state.get("category", ""))
        self._write_dashboard_state()
        try:
            fire_event(get_job_context().room.name, self.definition.direction, "phase_change", state)
        except Exception as e:
            self._log.warning("could not report the call stage: %s", e)

    @property
    def owner_name(self) -> str:
        return self._owner_name

    def goodbye_text(self) -> str:
        return self.definition.goodbye_for(self._owner_name, silence=self.silence_end)

    def _write_dashboard_state(self) -> None:
        write_dashboard_state(self._dashboard_state, self._log, self.definition.direction)
        # And through the call itself, for a calling page that shares no disk
        # with this process (see room_feed.py).
        try:
            room = get_job_context().room
        except Exception:  # not inside a call (a test, a script)
            return
        room_feed.publish(room, room_feed.STATE_ATTRIBUTE, self._dashboard_state, self._log)

    def mark_dashboard_ended(self, *, reason: str | None = None) -> None:
        """`reason` is why the call ended, as the dashboard's call record shows
        it: "normal", "silence_timeout", "caller_disconnected", "abusive_caller",
        "model_refused" or "model_error"."""
        self._dashboard_state.update({
            "active": False,
            "phase": "Ended",
            "reason": reason or ("silence_timeout" if self.silence_end else "normal"),
            "updated_at": datetime.datetime.now().isoformat(),
        })
        self._write_dashboard_state()

    def report_call_ended_early(self, room_name: str, reason: str | None = None) -> None:
        """ops_dashboard agents report the end of the call, with the dashboard
        state, before the goodbye is spoken."""
        self.mark_dashboard_ended(reason=reason)
        self.call_ended_reported = True
        fire_event(room_name, self.definition.direction, "call_ended", self.ended_payload(self._dashboard_state))

    async def hang_up(self, session, line: str, reason: str) -> bool:
        """Say `line` in full, then end the call and report it with `reason`.
        Returns False, doing nothing, when the call is already being ended."""
        if self.hanging_up:
            return False
        self.hanging_up = True
        room_name = get_job_context().room.name
        if self.definition.ops_dashboard:
            self.report_call_ended_early(room_name, reason=reason)
        try:
            # Wait until the line has fully played (not just started) before
            # hanging up, or deleting the room clips it.
            handle = session.say(line, allow_interruptions=False)
            await handle.wait_for_playout()
        except Exception as e:
            self._log.warning("closing line playback failed: %s", e)
        try:
            await delete_livekit_room(room_name)
            self._log.info("deleted room %s to end the call for the caller", room_name)
            if not self.definition.ops_dashboard:
                self.call_ended_reported = True
                fire_event(room_name, self.definition.direction, "call_ended", self.ended_payload({
                    "owner": self._owner_name,
                    "reason": reason,
                }))
        except Exception as e:
            self._log.warning("delete_room failed: %s", e)
        return True

    async def _lookup_and_apply(self, mobile_number: str, no_match_note: str = "") -> str:
        """Shared lookup logic for lookup_customer and use_caller_id: fetch the record,
        stash it on the agent, and push it into the live system prompt via
        update_instructions() so the rest of the call is grounded in the real record."""
        db = _customer_db()
        self._lookup_attempts += 1
        user_context = db.get_user_context(mobile_number)
        if not user_context:
            return (
                "NO MATCH: No customer record was found for this mobile number. "
                + no_match_note +
                "If this was already the second attempt, apologize, proceed without "
                "personalization, and note that manual account verification may be "
                "needed, then move on to asking how you can help them."
            )
        name = db.owner_first_name(user_context)
        self._owner_name = name
        self._user_context = user_context
        try:
            await self.update_instructions(self.definition.build_instructions(user_context, name))
        except Exception as e:
            self._log.warning("failed to update instructions after lookup: %s", e)

        if self._dashboard_state is not None:
            self.stages.identified()
            self._dashboard_state.update({
                "identified": True,
                "phase": "Listening",
                "updated_at": datetime.datetime.now().isoformat(),
                **parse_context_fields(user_context),
            })
            if self._stages_in_code:
                self._publish_stage()
            else:
                self._write_dashboard_state()
        return (
            "MATCH FOUND. Read the following details back to the caller in one short, "
            "plain sentence and ask them to confirm it's correct before proceeding:\n"
            + user_context
        )

    # ── Tools ──
    # Each tool's docstring is its LLM-facing description. Changing one changes
    # what the model is told, so it shows up in tests/test_agent_snapshot.py.

    def _build_tools(self) -> list:
        builders = {
            "book_appointment": self._book_appointment_tool,
            "end_call": self._end_call_tool,
            "lookup_customer": self._lookup_customer_tool,
            "report_dashboard_state": self._report_dashboard_state_tool,
            "search_knowledge_base": self._search_knowledge_base_tool,
            "use_caller_id": self._use_caller_id_tool,
        }
        # Alphabetical, which is the order LiveKit gave the tools when they were
        # methods on the agent class; the LLM sees them in this order.
        return [builders[name]() for name in sorted(self.definition.tools)]

    def _lookup_customer_tool(self):
        log = self._log

        @function_tool
        async def lookup_customer(mobile_number: str) -> str:
            """Look up the caller's account in the customer database using the registered
            mobile number they just stated. Call this immediately after the caller provides
            their mobile number, BEFORE asking anything else. Pass the number as digits,
            exactly as the caller said it. Never call it with a number the caller has not
            said in this call."""
            log.info("lookup_customer tool invoked with mobile_number: %s", mobile_number)
            refusal = self.guards.lookup_refusal(mobile_number)
            if refusal:
                log.info("lookup_customer refused: the caller has not said that number")
                return refusal
            return await self._lookup_and_apply(
                mobile_number,
                "Ask the caller to repeat their mobile number once. ",
            )

        return lookup_customer

    def _use_caller_id_tool(self):
        log = self._log

        @function_tool
        async def use_caller_id() -> str:
            """Call this INSTEAD of lookup_customer when the caller says to use the number
            they're calling from (e.g. "that's my registered number", "use my caller ID",
            "same number") rather than speaking their mobile number aloud. Resolves the
            actual number this call is coming from and looks up their account with it —
            do not ask them to repeat digits in this case."""
            log.info("use_caller_id tool invoked")
            phone = resolve_caller_phone_number()
            if not phone:
                return (
                    "CALLER ID UNAVAILABLE: The phone number for this call could not be "
                    "detected automatically (this can happen on non-phone calls). "
                    "Ask the caller to state their registered mobile number instead."
                )
            return await self._lookup_and_apply(
                phone,
                f"The detected caller ID was {phone}. Ask the caller to state their "
                "registered mobile number instead, in case it differs from the number "
                "they're calling from. ",
            )

        return use_caller_id

    def _report_dashboard_state_tool(self):
        log = self._log

        @function_tool
        async def report_dashboard_state(phase: str, category: str = "", resolution: str = ""):
            """One-way reporting hook for an internal live ops dashboard — call this silently
            whenever you move into a new phase of the call (Listening, Resolution Lookup,
            Offering Resolution, Wrapping Up), per the DASHBOARD REPORTING RULE. Pass
            `category`, the matched complaint category, as soon as you have identified it
            and again on every later call. Purely for observability: it has no effect on
            the conversation, nothing is read back from it, and the caller must never be
            told about it."""
            log.info("report_dashboard_state: phase=%s category=%s resolution=%s", phase, category, resolution)
            self._dashboard_state["phase"] = phase
            self._dashboard_state["updated_at"] = datetime.datetime.now().isoformat()
            if category:
                self._dashboard_state["category"] = category
            if resolution:
                self._dashboard_state["resolution"] = resolution
            self._write_dashboard_state()
            fire_event(get_job_context().room.name, self.definition.direction, "phase_change", self._dashboard_state)
            spoke = self._spoke_this_reply
            answer = self.stage_reports.answer(phase, category, already_spoke=spoke)
            if answer != NOTED:
                log.info("report_dashboard_state: no category reported yet, asking for it")
            if ToolResult is not None and not needs_reply(answer, spoke):
                # The agent has said its piece this turn. Sending the model round
                # again would have it talk on over the customer's turn to speak.
                return ToolResult(answer, reply_required=False)
            return answer

        return report_dashboard_state

    def _search_knowledge_base_tool(self):
        log = self._log

        @function_tool
        async def search_knowledge_base(query: str) -> str:
            """Search the company knowledge base for policies, pricing, and services (e.g. grooming, OPD, vaccinations). Call this BEFORE saying you don't know the answer."""
            # In a thread: a search embeds the query, which is CPU work, and the
            # event loop carries the call's audio and turn-taking meanwhile.
            return await asyncio.to_thread(search_knowledge_base_impl, self._db_collection, query, log)

        return search_knowledge_base

    def _book_appointment_tool(self):
        log = self._log

        @function_tool
        async def book_appointment(appointment_type: str, day: str, time: str) -> str:
            """Book an appointment. This is the ONLY way to book one: saying it is booked does not book it. Call this as soon as the caller has said when they can come, whatever they said: one time, a window, or a part of the day. Pass `appointment_type` (for example "clinic visit", "video consultation", "grooming"), `day` in the caller's words (for example "tomorrow", "Saturday", "12 December") and `time` in the caller's words (for example "6 PM", "10:30 AM", "between 6 and 9 PM", "morning"). The tool checks the time. If it answers BOOKED, tell the caller the appointment is confirmed for that time. If it answers NOT BOOKED, nothing is booked: do what the answer says, and never tell the caller that anything is booked or confirmed."""
            booked, answer = self.booking.request(appointment_type, day, time)
            if booked:
                self.record_commitments(self.commitments.booked(self.booking.appointment_type, self.booking.booked))
            if booked and self._stages_in_code and self.stages.booked():
                self._publish_stage()
            log.info(
                "book_appointment(%r, %r, %r) -> %s", appointment_type, day, time,
                f"BOOKED {self.booking.booked.spoken}" if booked else answer.split(".")[0],
            )
            return answer

        return book_appointment

    def _end_call_tool(self):
        log = self._log

        @function_tool
        async def end_call(ctx: RunContext, abusive: bool = False) -> str | None:
            """You MUST call this tool to hang up and disconnect the call when the conversation is finished. Do NOT output a goodbye message in your text, just call this tool. The tool itself will say the final goodbye to the user and then disconnect. Set abusive to true ONLY when ending the call under the ABUSIVE CALLER RULE."""
            if abusive:
                log.info("end_call tool invoked for an abusive caller — closing line, then closing")
                await self.hang_up(ctx.session, ABUSIVE_CALLER_LINE, "abusive_caller")
                return None
            blocker = self.booking.end_call_blocker() or self.guards.end_call_blocker()
            if blocker:
                log.info("end_call refused: %s", blocker.split(".")[0])
                return blocker
            held = self.guards.end_call_refusal()
            if held:
                # The agent asked something in this very reply. Say nothing more:
                # the caller's answer starts the next turn.
                log.info("end_call refused: the agent has just asked a question")
                return ToolResult(held, reply_required=False) if ToolResult is not None else held
            log.info("end_call tool invoked — speaking goodbye, then closing")
            await self.hang_up(ctx.session, self.goodbye_text(), "silence_timeout" if self.silence_end else "normal")
            return None

        return end_call


# ── One call ──────────────────────────────────────────────────────────────────

async def run_call(ctx: JobContext, resolved, mcp_servers_task: "asyncio.Future | None" = None) -> None:
    """Run one call with the given definition. `resolved` is what
    definition_loader.resolve_definition() returned. ctx.connect() must already
    have been awaited."""
    definition: AgentDefinition = resolved.definition
    direction = definition.direction
    log = logger_for(definition)
    log.info(
        "agent definition %s (%s, version %s, sha256 %s)",
        definition.key, resolved.source, resolved.version, resolved.sha256[:12],
    )

    if definition.customer_context == "preloaded":
        db = _customer_db()
        identifier = resolve_customer_identifier(ctx)
        user_context = db.get_user_context(identifier)
        name = db.owner_first_name(user_context)

        log.info(f"--- STARTING CALL FOR USER ID: {identifier}, NAME: {name} ---")
        fire_event(ctx.room.name, direction, "call_started", {
            "owner": name,
            # Raw context blob, not parsed into structured fields — kept for the
            # audit-trail payload; doesn't map onto a Call column.
            "rawUserContext": user_context,
            "agentDefinition": definition_info(resolved),
        })
        instructions = definition.build_instructions(user_context, name)
    else:
        name = user_context = ""
        log.info("--- STARTING INBOUND CALL (caller identity unknown until mobile number is provided) ---")
        fire_event(ctx.room.name, direction, "call_started", {
            "agentDefinition": definition_info(resolved),
        })
        instructions = definition.build_instructions()

    greeting = definition.greeting_for(name)

    # CRM/MCP connections this company enabled on the Meridian dashboard. The list
    # is empty unless MERIDIAN_API_KEY is set and connections exist; when it is
    # empty the session is built exactly as it was before connections existed.
    mcp_servers = await (mcp_servers_task if mcp_servers_task is not None else load_mcp_servers())
    session = AgentSession(
        turn_handling=build_turn_handling(definition),
        **({"mcp_servers": mcp_servers} if mcp_servers else {}),
    )
    agent = ConfiguredAgent(definition, instructions, greeting, name, user_context=user_context)
    # call_id = this room's name, so every logged row can be traced back to this
    # specific call and its turns read in order via the Turn column.
    session.on("metrics_collected", make_metrics_handler(
        ctx.room.name, direction, latency_csv_for(definition), LATENCY_HEADER, log,
        on_row=lambda row: room_feed.publish(ctx.room, room_feed.LATENCY_ATTRIBUTE, row, log),
    ))

    # A model request that fails for good (Gemini blocking a reply as
    # PROHIBITED_CONTENT, or an error retries did not cure) leaves the agent with
    # nothing to say. LiveKit only closes the session after several of them, and
    # the caller hears silence meanwhile. End the call at once with a fixed line.
    session.on("error", lambda ev: end_call_on_model_error(agent, session, ev, log))

    # Fallback for the one hangup path neither end_call nor the silence watcher
    # covers: the CALLER disconnecting first (e.g. closing the browser tab or
    # hanging up the phone). Both of those already set agent.call_ended_reported
    # themselves, so this only fires call_ended when nothing else already did —
    # verified against a real caller-initiated hangup, which previously left the
    # row stuck at status "in_progress" forever with no endedAt.
    async def _report_call_ended_fallback() -> None:
        if agent.call_ended_reported:
            return
        agent.call_ended_reported = True
        if definition.ops_dashboard:
            # Written to the state file too, so the calling page stops showing
            # the call as in progress when the caller is the one who hangs up.
            agent.mark_dashboard_ended(reason="caller_disconnected")
            fire_event(ctx.room.name, direction, "call_ended", agent.ended_payload(agent._dashboard_state))
        else:
            fire_event(ctx.room.name, direction, "call_ended", agent.ended_payload({
                "owner": name,
                "reason": "caller_disconnected",
            }))

    ctx.add_shutdown_callback(_report_call_ended_fallback)

    # --- Silence Timeout Watcher ---
    silence_timeout = float(definition.silence.timeout_seconds)
    last_activity_time = asyncio.get_event_loop().time()
    last_user_spoke_time = asyncio.get_event_loop().time()
    is_agent_speaking = False
    is_user_speaking = False
    continuous_nudges = 0

    @session.on("user_state_changed")
    def on_user_state_changed(event):
        nonlocal last_activity_time, last_user_spoke_time, is_user_speaking, continuous_nudges
        state_str = str(getattr(event, "new_state", event)).lower()
        if "speaking" in state_str:
            is_user_speaking = True
            last_user_spoke_time = asyncio.get_event_loop().time()
            continuous_nudges = 0
        else:
            is_user_speaking = False
        last_activity_time = asyncio.get_event_loop().time()
        log.info(f"User state changed: {state_str}")

    @session.on("agent_state_changed")
    def on_agent_state_changed(event):
        nonlocal last_activity_time, is_agent_speaking, continuous_nudges
        state_str = str(getattr(event, "new_state", event)).lower()
        if "speaking" in state_str:
            is_agent_speaking = True
            # Intentionally NOT resetting continuous_nudges here, so that nudges don't reset their own counter!
        else:
            is_agent_speaking = False
        last_activity_time = asyncio.get_event_loop().time()
        log.info(f"Agent state changed: {state_str}")

    # Log what the agent actually says each turn -- nothing previously recorded the
    # agent's own text anywhere (only speaking/listening state), so a script-adherence
    # question ("why didn't it do Step 1A") was unanswerable from logs alone.
    # Each spoken line is also sent to the dashboard, which masks phone numbers and
    # stores it for the call's transcript and automatic review.
    transcript_seq = {"n": 0}

    @session.on("conversation_item_added")
    def on_conversation_item_added(event):
        item = event.item
        role = getattr(item, "role", None)
        text = getattr(item, "text_content", None)
        if role and text:
            log.info(f"[transcript] {role}: {text!r}")
            try:
                agent.call_line(role, text)
            except Exception as e:  # stage tracking must never break a call
                log.warning("call stage update failed: %s", e)
            if role in ("user", "assistant"):
                fire_event(ctx.room.name, direction, "transcript", {
                    "seq": transcript_seq["n"],
                    "role": role,
                    "text": text,
                })
                transcript_seq["n"] += 1

    # Temporary diagnostics for the "agent doesn't stop talking on interruption"
    # report: log every interim/final transcript (so we can see whether STT is
    # producing words while the agent is mid-speech) and every false-interruption
    # resume decision (so we can see whether the framework is even attempting to
    # pause/interrupt at all, vs. attempting it and then resuming).
    @session.on("user_input_transcribed")
    def on_user_input_transcribed(event):
        log.info(
            f"[interrupt-debug] transcript={event.transcript!r} is_final={event.is_final} "
            f"agent_speaking={is_agent_speaking}"
        )

    @session.on("agent_false_interruption")
    def on_agent_false_interruption(event):
        log.info(f"[interrupt-debug] agent_false_interruption resumed={event.resumed}")

    # NOTE: a hand-rolled "wait 2s after an interruption, and if no words came through,
    # assume it was noise and stay silent" watcher used to live here. It duplicated,
    # and raced against, the framework's own resume_false_interruption /
    # false_interruption_timeout mechanism, which pauses (not fully cuts) the agent's
    # speech on a VAD blip and resumes it from where it paused if nothing real follows.
    # It was removed rather than kept as an uncoordinated second opinion.

    async def silence_watcher():
        nonlocal last_activity_time, is_user_speaking, is_agent_speaking, continuous_nudges
        log.info("Silence watcher started")
        # Loop as long as the room remains connected
        try:
            while True:
                state = ctx.room.connection_state
                state_str = getattr(state, "name", str(state))
                if "DISCONNECTED" in state_str or state == 3:
                    break

                await asyncio.sleep(1)
                if agent.hanging_up:  # end_call or a failed model request is ending the call
                    break
                now = asyncio.get_event_loop().time()
                # If flags are stuck for more than 40s, force reset them
                if is_user_speaking and now - last_activity_time > 40.0:
                    is_user_speaking = False
                if is_agent_speaking and now - last_activity_time > 40.0:
                    is_agent_speaking = False

                if not is_agent_speaking and not is_user_speaking:
                    if now - last_activity_time > silence_timeout:
                        continuous_nudges += 1
                        last_activity_time = asyncio.get_event_loop().time()  # Reset timer

                        if continuous_nudges >= definition.silence.max_nudges:
                            log.info("Max nudges reached. Ending call due to silence.")
                            try:
                                # Mark the agent so end_call (if triggered) also uses the right message
                                agent.silence_end = True
                                agent.hanging_up = True
                                if definition.ops_dashboard:
                                    agent.report_call_ended_early(ctx.room.name)
                                # Read the owner name now — with "lookup" it may have
                                # been resolved mid-call.
                                bye = agent.goodbye_text()
                                handle = session.say(bye, allow_interruptions=False)
                                await handle.wait_for_playout()
                                await delete_livekit_room(ctx.room.name)
                                if not definition.ops_dashboard:
                                    agent.call_ended_reported = True
                                    fire_event(ctx.room.name, direction, "call_ended", agent.ended_payload({
                                        "owner": name,
                                        "reason": "silence_timeout",
                                    }))
                                break
                            except Exception as e:
                                log.warning(f"Failed to end call on timeout: {e}")
                                break
                        else:
                            log.info(f"Silence timeout triggered (nudge {continuous_nudges}). Nudging user.")
                            try:
                                session.say(definition.silence.nudge, allow_interruptions=True)
                            except Exception as e:
                                log.warning(f"Failed to nudge: {e}")
        except Exception as e:
            log.error(f"Silence watcher error: {e}")

    silence_task = asyncio.create_task(silence_watcher())
    background_tasks.add(silence_task)
    silence_task.add_done_callback(background_tasks.discard)
    # -------------------------------

    async def speak_greeting():
        nonlocal last_activity_time
        # A short settle so the caller's client finishes subscribing to the new
        # audio track before the agent starts talking (not a substitute for readiness —
        # session.start() below has ALREADY been awaited by the time this runs).
        await asyncio.sleep(0.3)
        try:
            handle = session.say(greeting)
            log.info(f"Spoke greeting: {greeting}")
            # wait for the greeting to finish playing!
            await handle.wait_for_playout()
            # Reset timer after greeting COMPLETES so the user has full time to respond
            last_activity_time = asyncio.get_event_loop().time()
        except Exception as e:
            log.error(f"Failed to speak greeting in entrypoint: {e}")

    from livekit.agents.voice.room_io import RoomOptions, AudioInputOptions

    # noise_cancellation.NC() (plain stationary-noise cancellation) used to panic on
    # session teardown against livekit-plugins-noise-cancellation 0.2.6. Upgrading to
    # 0.3.0 and switching to BVC() (Background Voice Cancellation — trained to isolate
    # one foreground speaker from other simultaneous human voices) resolved the panic
    # AND is the correct tool for "the agent hears background voices as if they were
    # the caller." On machines where the plugin cannot load, calls run without it.
    room_options_kwargs = {}
    noise_cancellation = _noise_cancellation()
    if noise_cancellation is not None:
        room_options_kwargs["audio_input"] = AudioInputOptions(
            noise_cancellation=noise_cancellation.BVC()
        )

    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=RoomOptions(**room_options_kwargs)
    )

    # Pre-warm the Sarvam TTS WebSocket immediately after the session starts
    # (and STT is now listening). This opens the WebSocket connection in the
    # background so the first word of the greeting has zero cold-start delay.
    try:
        agent.tts.prewarm()
        log.info("Sarvam TTS WebSocket pre-warm initiated.")
    except Exception as e:
        log.warning(f"TTS prewarm failed (non-fatal): {e}")

    # Only speak the greeting once session.start() above has actually finished —
    # on a cold start (worker just launched / been idle) that call can take well
    # over a second, and racing it against a blind sleep fired the greeting into an
    # audio pipeline that wasn't ready yet, so the agent said nothing.
    greeting_task = asyncio.create_task(speak_greeting())
    background_tasks.add(greeting_task)
    greeting_task.add_done_callback(background_tasks.discard)


def _noise_cancellation():
    """The worker entry points import this plugin at module level (and log if it
    is unavailable); this only picks it up."""
    try:
        from livekit.plugins import noise_cancellation

        return noise_cancellation
    except Exception:
        return None


async def run_agent(ctx: JobContext, builtin: AgentDefinition | None = None) -> None:
    """Body of every worker's job entrypoint: connect, work out which definition
    this call runs, and run it.

    With `builtin`, the call runs that agent: the version published on the
    dashboard if there is one, otherwise `builtin` itself. Without it the agent
    is named by the job (see agent_worker.py).

    Entry points must stay plain module-level functions that call this, because
    LiveKit hands the entrypoint to a separate job process by reference.
    """
    import definition_loader

    await ctx.connect()
    key = builtin.key if builtin is not None else definition_loader.agent_key_for_job(ctx)
    # Fetched alongside the definition so resolving it adds no time to call setup.
    mcp_servers_task = asyncio.ensure_future(load_mcp_servers())
    resolved = await definition_loader.resolve_definition(key, builtin=builtin)
    await run_call(ctx, resolved, mcp_servers_task)
