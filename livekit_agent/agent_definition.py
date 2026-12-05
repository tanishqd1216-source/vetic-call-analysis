"""What makes one voice agent different from another, as data.

An AgentDefinition holds everything agent_runtime.py needs to run a call:
persona and prompts, greeting and goodbye lines, which tools the LLM gets, the
voice, the model, and the turn-taking tuning. The runtime is the same for every
agent; only the definition changes.

Definitions are plain JSON underneath (to_dict / from_dict), so the dashboard
can store and version them. The two built-in ones live next to their prompts
in agent_outbound.py and agent_inbound.py.

This module uses the standard library only, so it can be imported anywhere.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Callable

SCHEMA_VERSION = 1

DIRECTIONS = ("inbound", "outbound")

# How the agent learns who it is talking to.
#   preloaded: the customer record is loaded before the call starts and is in
#              the prompt from the first word (an outbound call to a known person).
#   lookup:    the caller is unknown at first; the agent asks, then looks the
#              record up mid-call with the lookup_customer / use_caller_id tools.
CONTEXT_MODES = ("preloaded", "lookup")

# Tools implemented by agent_runtime.py. A definition switches them on by name.
KNOWN_TOOLS = (
    "book_appointment",
    "end_call",
    "lookup_customer",
    "report_dashboard_state",
    "search_knowledge_base",
    "use_caller_id",
)
_LOOKUP_TOOLS = ("lookup_customer", "use_caller_id")


class DefinitionError(ValueError):
    """The definition is malformed or internally inconsistent."""


# ── Prompt assembly ───────────────────────────────────────────────────────────
# An assembler turns the stored prompt parts plus what is known about the
# customer into the system prompt. They are code, chosen by name, because some
# of the templating is business logic rather than text.

def _assemble_sections(base_rules: str, call_flow: str, user_context: str, owner_name: str,
                       identified_caller_note: str) -> str:
    """Rules, then the customer record if there is one, then a note naming the
    caller once they are identified, then the call flow."""
    parts = [base_rules]
    if user_context:
        parts.append(user_context)
    if owner_name and identified_caller_note:
        parts.append(identified_caller_note.replace("{owner_name}", owner_name))
    parts.append(call_flow)
    return "\n\n".join(parts)


def _assemble_vetic_service_recovery(base_rules: str, call_flow: str, user_context: str, owner_name: str,
                                     identified_caller_note: str) -> str:
    """Vetic's outbound win-back prompt: the record's last service and pet name
    are substituted into the rules and the call flow."""
    app_type = "appointment"
    team_name = "grooming/clinic team"

    for line in (user_context or "").split("\n"):
        if line.startswith("- Last service / appointment type:"):
            app_type = line.split(":", 1)[1].strip()
            break

    # Normalize app_type for friendly flow
    friendly_type = app_type
    if "grooming" in app_type.lower():
        friendly_type = "grooming appointment"
        team_name = "grooming team"
    elif "opd" in app_type.lower() or "consultation" in app_type.lower():
        friendly_type = "OPD appointment"
        team_name = "clinic team"
    else:
        friendly_type = f"{app_type} appointment"
        team_name = "clinic team"

    # Parse Pet Name for dynamic injection
    pet_name = "your pet"
    for line in (user_context or "").split("\n"):
        if line.startswith("- Pet name:"):
            parsed_name = line.split(":", 1)[1].strip()
            if parsed_name and parsed_name.lower() != "nan":
                pet_name = parsed_name
            break

    # Replace hardcoded placeholders in BASE_RULES and CALL_FLOW dynamically
    rules = base_rules.replace("grooming appointment", friendly_type)
    rules = rules.replace("{name}", owner_name)

    flow = call_flow.replace("grooming feedback", f"{friendly_type} feedback")
    flow = flow.replace("grooming/clinic team", team_name)
    flow = flow.replace("[Pet Name]", pet_name)
    flow = flow.replace("{name}", owner_name)

    parts = [rules]
    if user_context:
        parts.append(user_context)
    parts.append(flow)
    return "\n\n".join(parts)


PROMPT_ASSEMBLERS: dict[str, Callable[[str, str, str, str, str], str]] = {
    "sections": _assemble_sections,
    "vetic_service_recovery": _assemble_vetic_service_recovery,
}


def assemble_prompt(assembler: str, base_rules: str, call_flow: str, user_context: str = "",
                    owner_name: str = "", identified_caller_note: str = "") -> str:
    try:
        build = PROMPT_ASSEMBLERS[assembler]
    except KeyError:
        raise DefinitionError(f"unknown prompt assembler {assembler!r}") from None
    return build(base_rules, call_flow, user_context, owner_name, identified_caller_note)


# ── The definition ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Prompt:
    base_rules: str
    call_flow: str
    assembler: str = "sections"
    # Added to the prompt once the caller is identified; {owner_name} is replaced.
    identified_caller_note: str = ""


@dataclass(frozen=True)
class Greeting:
    """First thing the agent says. {name} in `named` is the customer's first name."""
    anonymous: str
    named: str = ""


@dataclass(frozen=True)
class Goodbye:
    """What end_call says before hanging up. The silence variants are used when
    the call ends because the caller stopped responding."""
    normal: str
    normal_named: str
    silence: str
    silence_named: str


@dataclass(frozen=True)
class SpeechToText:
    prompt: str  # vocabulary hint for the transcriber
    model: str = "saaras:v3"
    language: str = "en-IN"


@dataclass(frozen=True)
class TextToSpeech:
    speaker: str = "priya"
    model: str = "bulbul:v3"
    language: str = "en-IN"
    sample_rate: int = 22050
    codec: str = "linear16"


@dataclass(frozen=True)
class TurnTaking:
    # Longest the agent waits after the caller seems to stop, in seconds.
    endpointing_max_delay: float
    # Per-language probability below which the turn detector treats the caller
    # as not finished. None keeps the detector's own defaults.
    turn_detector_unlikely_threshold: dict[str, float] | None = None
    interruption_min_duration: float = 0.5
    interruption_min_words: int = 0
    preemptive_tts: bool = True


@dataclass(frozen=True)
class Silence:
    timeout_seconds: float = 15
    max_nudges: int = 2
    nudge: str = "Hello? Are you still there?"


@dataclass(frozen=True)
class AgentDefinition:
    key: str  # stable identifier, e.g. "vetic_outbound"
    name: str
    direction: str
    prompt: Prompt
    greeting: Greeting
    goodbye: Goodbye
    stt: SpeechToText
    turn_taking: TurnTaking
    tools: tuple[str, ...]
    customer_context: str = "preloaded"
    # Track the call's phase for the live operations dashboard, and report the
    # end of the call with that state before saying goodbye.
    ops_dashboard: bool = False
    tts: TextToSpeech = field(default_factory=TextToSpeech)
    silence: Silence = field(default_factory=Silence)
    llm_model: str = "gpt-4o-mini"
    knowledge_collection: str = "vetic_knowledge"
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "tools", tuple(self.tools))
        _validate(self)

    # ── What the runtime asks for ──

    def build_instructions(self, user_context: str = "", owner_name: str = "") -> str:
        return assemble_prompt(
            self.prompt.assembler, self.prompt.base_rules, self.prompt.call_flow,
            user_context, owner_name, self.prompt.identified_caller_note,
        )

    def greeting_for(self, name: str = "") -> str:
        if name and self.greeting.named:
            return self.greeting.named.replace("{name}", name)
        return self.greeting.anonymous

    def goodbye_for(self, name: str = "", *, silence: bool = False) -> str:
        if silence:
            return self.goodbye.silence_named.replace("{name}", name) if name else self.goodbye.silence
        return self.goodbye.normal_named.replace("{name}", name) if name else self.goodbye.normal

    # ── Serialization ──

    def to_dict(self) -> dict[str, Any]:
        data = _plain(asdict(self))
        data["tools"] = list(self.tools)
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "AgentDefinition":
        if not isinstance(data, dict):
            raise DefinitionError("a definition must be a JSON object")
        version = data.get("schema_version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            raise DefinitionError(f"unsupported schema_version {version!r} (this runtime understands {SCHEMA_VERSION})")
        try:
            return cls(**_build_kwargs(cls, data, "definition"))
        except TypeError as e:  # a missing required field
            raise DefinitionError(str(e)) from None

    def content_hash(self) -> str:
        """sha256 of the canonical JSON form. Two definitions with the same hash
        behave the same; the dashboard computes it the same way."""
        return hashlib.sha256(canonical_json(self.to_dict()).encode("utf-8")).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _plain(value: Any) -> Any:
    """Whole floats become ints, so 15.0 and 15 serialize (and hash) the same
    here and in the dashboard's JavaScript."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


_NESTED = {
    "prompt": Prompt,
    "greeting": Greeting,
    "goodbye": Goodbye,
    "stt": SpeechToText,
    "tts": TextToSpeech,
    "turn_taking": TurnTaking,
    "silence": Silence,
}


def _build_kwargs(cls, data: dict, where: str) -> dict:
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise DefinitionError(f"unknown field(s) in {where}: {', '.join(unknown)}")
    kwargs = {}
    for name, value in data.items():
        nested = _NESTED.get(name) if cls is AgentDefinition else None
        if nested is not None:
            if not isinstance(value, dict):
                raise DefinitionError(f"{where}.{name} must be an object")
            try:
                value = nested(**_build_kwargs(nested, value, f"{where}.{name}"))
            except TypeError as e:
                raise DefinitionError(f"{where}.{name}: {e}") from None
        kwargs[name] = value
    return kwargs


def _require_text(value: Any, where: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise DefinitionError(f"{where} must be {'a string' if allow_empty else 'a non-empty string'}")


def _require_number(value: Any, where: str, *, minimum: float = 0, integer: bool = False) -> None:
    ok = isinstance(value, int) if integer else isinstance(value, (int, float))
    if not ok or isinstance(value, bool) or value < minimum:
        raise DefinitionError(f"{where} must be {'an integer' if integer else 'a number'} >= {minimum}")


def _validate(d: AgentDefinition) -> None:
    _require_text(d.key, "key")
    if not all(c.isalnum() or c in "_-" for c in d.key):
        raise DefinitionError("key may only contain letters, digits, '_' and '-'")
    _require_text(d.name, "name")
    if d.direction not in DIRECTIONS:
        raise DefinitionError(f"direction must be one of {DIRECTIONS}")
    if d.customer_context not in CONTEXT_MODES:
        raise DefinitionError(f"customer_context must be one of {CONTEXT_MODES}")
    if not isinstance(d.ops_dashboard, bool):
        raise DefinitionError("ops_dashboard must be true or false")

    for part, cls in _NESTED.items():
        if not isinstance(getattr(d, part), cls):
            raise DefinitionError(f"{part} must be an object")

    _require_text(d.prompt.base_rules, "prompt.base_rules")
    _require_text(d.prompt.call_flow, "prompt.call_flow")
    _require_text(d.prompt.identified_caller_note, "prompt.identified_caller_note", allow_empty=True)
    if d.prompt.assembler not in PROMPT_ASSEMBLERS:
        raise DefinitionError(f"prompt.assembler must be one of {sorted(PROMPT_ASSEMBLERS)}")

    _require_text(d.greeting.anonymous, "greeting.anonymous")
    _require_text(d.greeting.named, "greeting.named", allow_empty=True)
    for name in ("normal", "normal_named", "silence", "silence_named"):
        _require_text(getattr(d.goodbye, name), f"goodbye.{name}")

    _require_text(d.stt.prompt, "stt.prompt", allow_empty=True)
    for name in ("model", "language"):
        _require_text(getattr(d.stt, name), f"stt.{name}")
    for name in ("speaker", "model", "language", "codec"):
        _require_text(getattr(d.tts, name), f"tts.{name}")
    _require_number(d.tts.sample_rate, "tts.sample_rate", minimum=8000, integer=True)
    _require_text(d.llm_model, "llm_model")
    _require_text(d.knowledge_collection, "knowledge_collection")

    t = d.turn_taking
    _require_number(t.endpointing_max_delay, "turn_taking.endpointing_max_delay", minimum=0.1)
    _require_number(t.interruption_min_duration, "turn_taking.interruption_min_duration")
    _require_number(t.interruption_min_words, "turn_taking.interruption_min_words", integer=True)
    if not isinstance(t.preemptive_tts, bool):
        raise DefinitionError("turn_taking.preemptive_tts must be true or false")
    threshold = t.turn_detector_unlikely_threshold
    if threshold is not None:
        if not isinstance(threshold, dict) or not threshold:
            raise DefinitionError("turn_taking.turn_detector_unlikely_threshold must be an object or null")
        for language, value in threshold.items():
            _require_text(language, "turn_taking.turn_detector_unlikely_threshold language")
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value < 1:
                raise DefinitionError("turn_taking.turn_detector_unlikely_threshold values must be between 0 and 1")

    _require_number(d.silence.timeout_seconds, "silence.timeout_seconds", minimum=1)
    _require_number(d.silence.max_nudges, "silence.max_nudges", minimum=1, integer=True)
    _require_text(d.silence.nudge, "silence.nudge")

    if not d.tools or not all(isinstance(t, str) for t in d.tools):
        raise DefinitionError("tools must be a non-empty list of tool names")
    unknown = sorted(set(d.tools) - set(KNOWN_TOOLS))
    if unknown:
        raise DefinitionError(f"unknown tool(s): {', '.join(unknown)} (known: {', '.join(KNOWN_TOOLS)})")
    if len(set(d.tools)) != len(d.tools):
        raise DefinitionError("tools must not repeat")
    if "end_call" not in d.tools:
        raise DefinitionError("tools must include end_call, or the agent cannot hang up")
    if d.customer_context == "lookup" and not any(t in d.tools for t in _LOOKUP_TOOLS):
        raise DefinitionError("customer_context 'lookup' needs lookup_customer or use_caller_id in tools")
    if d.customer_context != "lookup" and any(t in d.tools for t in _LOOKUP_TOOLS):
        raise DefinitionError("lookup_customer / use_caller_id need customer_context 'lookup'")
    # ops_dashboard alone tracks the call's stage in code (call_stage.StageTracker).
    # The reporting tool, from before that, still needs it.
    if "report_dashboard_state" in d.tools and not d.ops_dashboard:
        raise DefinitionError("report_dashboard_state needs ops_dashboard")
