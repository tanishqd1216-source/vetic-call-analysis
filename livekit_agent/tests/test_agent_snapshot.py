"""The agents must keep handing the LLM and the speech stack exactly what they
did before the shared-runtime refactor. See tests/agent_snapshot.py.

    pip install pytest python-dotenv pandas openpyxl "httpx>=0.27" \
        "livekit-agents[openai,mcp]~=1.2" "livekit-plugins-sarvam~=1.2" "livekit-plugins-silero~=1.2"
    pytest tests/test_agent_snapshot.py
"""

import json
import os
import sys

import pytest

pytest.importorskip("livekit.plugins.openai")
pytest.importorskip("livekit.plugins.sarvam")
pytest.importorskip("livekit.plugins.silero")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import agent_snapshot  # noqa: E402


@pytest.fixture(scope="module")
def snapshots():
    with open(agent_snapshot.GOLDEN_PATH, encoding="utf-8") as f:
        golden = json.load(f)
    return golden, agent_snapshot.build_snapshot()


HINT = (
    "If this change is intended, re-run the eval harness (tests/eval/) and then "
    "refresh the golden file with: python tests/agent_snapshot.py --write"
)


@pytest.mark.parametrize("direction", ["outbound", "inbound"])
@pytest.mark.parametrize("section", ["base_rules", "call_flow", "prompts", "agent_instructions_sha256"])
def test_system_prompt_is_unchanged(snapshots, direction, section):
    golden, current = snapshots
    assert current[direction][section] == golden[direction][section], HINT


@pytest.mark.parametrize("direction", ["outbound", "inbound"])
def test_tools_are_unchanged(snapshots, direction):
    golden, current = snapshots
    assert [t["name"] for t in current[direction]["tools"]] == [t["name"] for t in golden[direction]["tools"]], HINT
    for now, before in zip(current[direction]["tools"], golden[direction]["tools"]):
        assert now == before, f"tool {before['name']} changed. {HINT}"


@pytest.mark.parametrize("direction", ["outbound", "inbound"])
@pytest.mark.parametrize("component", ["stt", "tts", "llm", "vad"])
def test_speech_and_llm_settings_are_unchanged(snapshots, direction, component):
    golden, current = snapshots
    assert current[direction]["components"][component] == golden[direction]["components"][component], HINT


def test_nothing_else_in_the_snapshot_moved(snapshots):
    golden, current = snapshots
    assert current == golden, HINT
