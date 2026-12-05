"""Characterization snapshot of everything the two Vetic agents hand to the LLM
and the speech stack: assembled system prompts, tool schemas (in order), and the
STT / TTS / LLM / VAD constructor arguments.

It exists to prove a refactor changed nothing. `tests/golden/agent_snapshot.json`
was generated from the code as it stood BEFORE the shared-runtime refactor
(commit 87129e32), and tests/test_agent_snapshot.py asserts the current code
still produces exactly the same snapshot.

    python tests/agent_snapshot.py                 # print the snapshot
    python tests/agent_snapshot.py --write          # rewrite the golden file

The golden file was produced with livekit-agents 1.9.0; a LiveKit release that
renders tool schemas differently will show up here too.

Only rewrite the golden file for an INTENDED change to a prompt, a tool or a
speech setting, and re-run the eval harness (tests/eval/) when you do: the
agents are sensitive to prompt wording.

Needs the agent's real dependencies (livekit-agents plus the openai, sarvam and
silero plugins) but no credentials and no network.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_AGENT_DIR = os.path.dirname(HERE)
GOLDEN_PATH = os.path.join(HERE, "golden", "agent_snapshot.json")

_RECORD_HEADER = (
    "CUSTOMER RECORD ON FILE (the person you are calling).\n"
    "VERIFY each detail with the customer in your own words; do NOT assume it is "
    "correct until they confirm:"
)


def _record(*lines: str) -> str:
    return "\n".join([_RECORD_HEADER, *lines])


CONTEXTS = {
    "grooming": _record(
        "- Owner name: Mrs. Kavita Sharma",
        "- Pet name: Bruno",
        "- Last service / appointment type: Grooming",
        "- Last appointment date: 2026-07-01",
        "- Clinic: Vetic Indiranagar",
        "- City: Bengaluru",
    ),
    "opd": _record(
        "- Owner name: Rahul Mehta",
        "- Pet name: Simba",
        "- Last service / appointment type: OPD Consultation",
        "- Clinic: Vetic Powai",
    ),
    "other_service": _record(
        "- Owner name: Asha",
        "- Pet name: Coco",
        "- Last service / appointment type: Vaccination",
    ),
    "pet_name_nan": _record(
        "- Owner name: Dev",
        "- Pet name: nan",
        "- Last service / appointment type: Home Grooming",
    ),
    "no_fields": _record("- Owner name: Meera"),
    "empty": "",
}

# (fixture name, context key, owner first name)
OUTBOUND_PROMPT_CASES = [
    ("grooming", "grooming", "Kavita"),
    ("opd", "opd", "Rahul"),
    ("other_service", "other_service", "Asha"),
    ("pet_name_nan", "pet_name_nan", "Dev"),
    ("no_fields", "no_fields", "Meera"),
    ("no_record", "empty", ""),
]
INBOUND_PROMPT_CASES = [
    ("call_start", "empty", ""),
    ("identified", "grooming", "Kavita"),
    ("record_without_name", "grooming", ""),
    ("name_without_record", "empty", "Kavita"),
]

_ENV_DEFAULTS = {
    "OPENAI_API_KEY": "sk-snapshot-not-a-real-key",
    "SARVAM_API_KEY": "snapshot-not-a-real-key",
}
# Anything that would make the snapshot depend on the machine it runs on.
_ENV_CLEARED = (
    "SARVAM_STT_MODEL", "SARVAM_STT_LANGUAGE", "SARVAM_TARGET_LANG", "SARVAM_TTS_MODEL",
    "SARVAM_SPEAKER", "SARVAM_SAMPLE_RATE", "SARVAM_OUTPUT_AUDIO_CODEC", "HEADROOM_PROXY_URL",
    "SARVAM_POSITIVE_SPEECH_THRESHOLD", "SARVAM_START_VOLUME_THRESHOLD", "SARVAM_MIN_SPEECH_FRAMES",
    "SARVAM_FIRST_TURN_MIN_SPEECH_FRAMES", "SARVAM_INTERRUPT_MIN_SPEECH_FRAMES",
    "SARVAM_PRE_SPEECH_PAD_FRAMES", "MERIDIAN_API_KEY",
    # The snapshot describes the default provider, OpenAI (see llm_provider.py).
    "LLM_PROVIDER", "JUDGE_LLM_PROVIDER", "GROQ_LLM_MODEL", "GROQ_STRONG_MODEL", "GROQ_BASE_URL",
    "GEMINI_LLM_MODEL", "GEMINI_STRONG_MODEL", "GEMINI_BASE_URL",
    "BEDROCK_LLM_MODEL", "BEDROCK_STRONG_MODEL", "BEDROCK_BASE_URL",
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)


class _Recorder:
    """Wraps the speech/LLM constructors so the arguments each agent passes are
    captured, while the real objects are still built."""

    def __init__(self):
        self.calls: dict[str, dict] = {}
        self._restore = []

    def wrap(self, owner, attr: str, label: str) -> None:
        original = getattr(owner, attr)

        def recording(*args, **kwargs):
            call = dict(kwargs)
            if args:
                call["__args__"] = list(args)
            for secret in ("api_key",):
                if secret in call and call[secret]:
                    call[secret] = "<set>"
            self.calls[label] = _jsonable(call)
            return original(*args, **kwargs)

        setattr(owner, attr, recording)
        self._restore.append((owner, attr, original))

    def restore(self) -> None:
        for owner, attr, original in reversed(self._restore):
            setattr(owner, attr, original)
        self._restore.clear()


def _make_agent(mod, direction: str, instructions: str, greeting: str, owner: str):
    """Build one agent instance with either the pre-refactor classes or the
    shared runtime, whichever this checkout has."""
    legacy = getattr(mod, "VeticAgent" if direction == "outbound" else "InboundVeticAgent", None)
    if legacy is not None:
        return legacy(instructions, greeting, owner) if direction == "outbound" else legacy(instructions, greeting)
    runtime = importlib.import_module("agent_runtime")
    return runtime.ConfiguredAgent(mod.DEFINITION, instructions, greeting, owner)


def _tool_snapshot(agent) -> list[dict]:
    from livekit.agents import llm

    out = []
    for tool in agent.tools:
        schema = llm.utils.build_legacy_openai_schema(tool, internally_tagged=True)
        out.append(_jsonable(schema))
    return out


def _snapshot_direction(direction: str, prompt_cases) -> dict:
    from livekit.plugins import openai, sarvam, silero

    mod = importlib.import_module(f"agent_{direction}")
    # Importing an agent loads the checkout's .env (load_dotenv(override=True)),
    # which can hold machine-specific speech tuning. Clear it again so the
    # snapshot only reflects the code.
    for name in _ENV_CLEARED:
        os.environ.pop(name, None)

    prompts = {}
    for name, context_key, owner in prompt_cases:
        if direction == "inbound" and not CONTEXTS[context_key] and not owner:
            text = mod.build_instructions()
        else:
            text = mod.build_instructions(CONTEXTS[context_key], owner)
        prompts[name] = {"sha256": _sha(text), "chars": len(text)}

    recorder = _Recorder()
    recorder.wrap(sarvam, "STT", "stt")
    recorder.wrap(sarvam, "TTS", "tts")
    recorder.wrap(openai, "LLM", "llm")
    recorder.wrap(silero.VAD, "load", "vad")
    # Opening the knowledge base rewrites its SQLite file. It is not part of the
    # snapshot, so keep the agents away from it; they already tolerate it being
    # unavailable.
    try:
        import chromadb
    except ImportError:
        chromadb = None
    if chromadb is not None:
        def _no_knowledge_base(*args, **kwargs):
            raise RuntimeError("knowledge base disabled while snapshotting")

        original_client = chromadb.PersistentClient
        chromadb.PersistentClient = _no_knowledge_base
        recorder._restore.append((chromadb, "PersistentClient", original_client))
    try:
        instructions = mod.build_instructions(CONTEXTS["grooming"], "Kavita")
        agent = _make_agent(mod, direction, instructions, "Hello.", "Kavita")
    finally:
        recorder.restore()

    return {
        "base_rules": {"sha256": _sha(mod.BASE_RULES), "chars": len(mod.BASE_RULES)},
        "call_flow": {"sha256": _sha(mod.CALL_FLOW), "chars": len(mod.CALL_FLOW)},
        "prompts": prompts,
        "tools": _tool_snapshot(agent),
        "components": recorder.calls,
        "agent_instructions_sha256": _sha(agent.instructions),
    }


def build_snapshot(agent_dir: str = DEFAULT_AGENT_DIR) -> dict:
    agent_dir = os.path.abspath(agent_dir)
    for name in _ENV_CLEARED:
        os.environ.pop(name, None)
    for name, value in _ENV_DEFAULTS.items():
        os.environ[name] = value
    scratch = tempfile.mkdtemp(prefix="agent-snapshot-")
    # Both agents write their live dashboard state on construction.
    os.environ["DASHBOARD_STATE_PATH"] = os.path.join(scratch, "dashboard_state.json")
    os.environ["OUTBOUND_DASHBOARD_STATE_PATH"] = os.path.join(scratch, "dashboard_state_outbound.json")

    previous_cwd = os.getcwd()
    sys.path.insert(0, agent_dir)
    os.chdir(agent_dir)
    try:
        return {
            "outbound": _snapshot_direction("outbound", OUTBOUND_PROMPT_CASES),
            "inbound": _snapshot_direction("inbound", INBOUND_PROMPT_CASES),
        }
    finally:
        os.chdir(previous_cwd)
        sys.path.remove(agent_dir)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent-dir", default=DEFAULT_AGENT_DIR, help="livekit_agent directory to snapshot")
    parser.add_argument("--write", action="store_true", help="rewrite the golden file")
    parser.add_argument("--out", help="write the snapshot to this path instead of printing it")
    args = parser.parse_args()

    text = json.dumps(build_snapshot(args.agent_dir), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    target = GOLDEN_PATH if args.write else args.out
    if target:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"wrote {target}", file=sys.stderr)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
