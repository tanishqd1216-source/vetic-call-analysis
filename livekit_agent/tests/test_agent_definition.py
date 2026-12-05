"""AgentDefinition: validation, serialization, hashing, and the prompt
assemblers. Standard library only, so these run anywhere.

    pytest tests/test_agent_definition.py
"""

import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent_definition as ad  # noqa: E402
from agent_definition import AgentDefinition, DefinitionError  # noqa: E402


def minimal(**overrides) -> dict:
    data = {
        "key": "demo_sales",
        "name": "Demo sales agent",
        "direction": "outbound",
        "prompt": {"base_rules": "You are Asha.", "call_flow": "1. Greet.\n2. Help."},
        "greeting": {"anonymous": "Hello, this is Asha.", "named": "Hello {name}, this is Asha."},
        "goodbye": {
            "normal": "Goodbye.",
            "normal_named": "Goodbye, {name}.",
            "silence": "I could not hear you. Goodbye.",
            "silence_named": "I could not hear you, {name}. Goodbye.",
        },
        "stt": {"prompt": "yes, no"},
        "turn_taking": {"endpointing_max_delay": 2.0},
        "tools": ["end_call", "search_knowledge_base"],
    }
    data.update(overrides)
    return data


def test_a_new_agent_is_only_a_definition():
    d = AgentDefinition.from_dict(minimal())
    assert d.customer_context == "preloaded" and d.ops_dashboard is False
    assert d.tts.speaker == "priya" and d.llm_model == "gpt-4o-mini"
    assert d.silence.timeout_seconds == 15 and d.silence.max_nudges == 2
    assert d.build_instructions() == "You are Asha.\n\n1. Greet.\n2. Help."
    assert d.build_instructions("RECORD", "Ravi") == "You are Asha.\n\nRECORD\n\n1. Greet.\n2. Help."
    assert d.greeting_for("Ravi") == "Hello Ravi, this is Asha."
    assert d.greeting_for("") == "Hello, this is Asha."
    assert d.goodbye_for("Ravi") == "Goodbye, Ravi."
    assert d.goodbye_for("", silence=True) == "I could not hear you. Goodbye."
    assert d.goodbye_for("Ravi", silence=True) == "I could not hear you, Ravi. Goodbye."


def test_round_trips_through_json():
    d = AgentDefinition.from_dict(minimal(turn_taking={
        "endpointing_max_delay": 1.5, "turn_detector_unlikely_threshold": {"en": 0.4},
    }))
    again = AgentDefinition.from_dict(json.loads(json.dumps(d.to_dict())))
    assert again == d
    assert again.content_hash() == d.content_hash()
    assert d.to_dict()["tools"] == ["end_call", "search_knowledge_base"]


def test_content_hash_changes_with_any_field():
    base = AgentDefinition.from_dict(minimal())
    reworded = minimal()
    reworded["prompt"]["call_flow"] += " "
    assert AgentDefinition.from_dict(reworded).content_hash() != base.content_hash()
    assert AgentDefinition.from_dict(minimal(llm_model="gpt-4o")).content_hash() != base.content_hash()


def test_canonical_json_matches_the_dashboard():
    """The backend hashes definitions with the same canonical form (sorted keys,
    no spaces, whole floats as integers). Its test suite pins this same value."""
    value = {"b": 1.5, "a": 'é — "q"\n', "n": 15.0, "list": [1, 2.0, 0.4], "nested": {"z": None, "y": True}}
    text = ad.canonical_json(value)
    assert text == '{"a":"é — \\"q\\"\\n","b":1.5,"list":[1,2,0.4],"n":15,"nested":{"y":true,"z":null}}'
    import hashlib
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == CANONICAL_FIXTURE_SHA256


CANONICAL_FIXTURE_SHA256 = "fd0844c306343f51c5543243c7c1fb3359edff353404c50bd6f5f1f5d62f32e5"


@pytest.mark.parametrize("change, message", [
    ({"direction": "sideways"}, "direction"),
    ({"customer_context": "psychic"}, "customer_context"),
    ({"key": "has spaces"}, "key"),
    ({"tools": ["search_knowledge_base"]}, "end_call"),
    ({"tools": ["end_call", "fly_to_moon"]}, "unknown tool"),
    ({"tools": ["end_call", "end_call"]}, "repeat"),
    ({"tools": ["end_call", "lookup_customer"]}, "lookup"),
    ({"customer_context": "lookup"}, "lookup_customer or use_caller_id"),
    ({"tools": ["end_call", "report_dashboard_state"]}, "ops_dashboard"),
    ({"prompt": {"base_rules": "", "call_flow": "x"}}, "base_rules"),
    ({"prompt": {"base_rules": "x", "call_flow": "y", "assembler": "nope"}}, "assembler"),
    ({"turn_taking": {"endpointing_max_delay": 0}}, "endpointing_max_delay"),
    ({"turn_taking": {"endpointing_max_delay": 2, "turn_detector_unlikely_threshold": {"en": 4}}}, "between 0 and 1"),
    ({"silence": {"max_nudges": 0}}, "max_nudges"),
    ({"schema_version": 99}, "schema_version"),
    ({"voice": "priya"}, "unknown field"),
    ({"stt": {"prompt": "x", "accent": "en"}}, "unknown field"),
    ({"greeting": "hello"}, "greeting"),
])
def test_rejects_a_bad_definition(change, message):
    with pytest.raises(DefinitionError, match=message):
        AgentDefinition.from_dict(minimal(**change))


def test_stage_tracking_no_longer_needs_the_reporting_tool():
    """The stage is worked out in code now (call_stage.StageTracker); the
    reporting tool, from before that, still needs ops_dashboard."""
    assert AgentDefinition.from_dict(minimal(ops_dashboard=True)).ops_dashboard is True
    both = AgentDefinition.from_dict(minimal(ops_dashboard=True, tools=["end_call", "report_dashboard_state"]))
    assert "report_dashboard_state" in both.tools


def test_rejects_missing_required_fields():
    for missing in ("key", "prompt", "greeting", "goodbye", "stt", "turn_taking", "tools"):
        data = minimal()
        del data[missing]
        with pytest.raises(DefinitionError):
            AgentDefinition.from_dict(data)
    with pytest.raises(DefinitionError):
        AgentDefinition.from_dict(["not", "an", "object"])


def test_lookup_agent_adds_the_identified_caller_note():
    d = AgentDefinition.from_dict(minimal(
        direction="inbound",
        customer_context="lookup",
        tools=["end_call", "lookup_customer"],
        prompt={"base_rules": "RULES", "call_flow": "FLOW", "identified_caller_note": "Caller is {owner_name}."},
    ))
    assert d.build_instructions() == "RULES\n\nFLOW"
    assert d.build_instructions("RECORD", "Kavita") == "RULES\n\nRECORD\n\nCaller is Kavita.\n\nFLOW"
    assert d.build_instructions("RECORD", "") == "RULES\n\nRECORD\n\nFLOW"


def test_vetic_service_recovery_assembler_substitutes_the_record():
    record = "- Pet name: Bruno\n- Last service / appointment type: OPD Consultation"
    text = ad.assemble_prompt(
        "vetic_service_recovery",
        "About your grooming appointment.",
        "Ask about [Pet Name]. Escalate to the grooming/clinic team. Log grooming feedback.",
        record, "Rahul",
    )
    assert text == (
        "About your OPD appointment.\n\n" + record + "\n\n"
        "Ask about Bruno. Escalate to the clinic team. Log OPD appointment feedback."
    )
    no_record = ad.assemble_prompt("vetic_service_recovery", "grooming appointment", "[Pet Name]", "", "")
    assert no_record == "appointment appointment\n\nyour pet"


def test_definitions_are_immutable():
    d = AgentDefinition.from_dict(minimal())
    with pytest.raises(Exception):
        d.llm_model = "other"
    original = copy.deepcopy(d.to_dict())
    d.to_dict()["prompt"]["base_rules"] = "tampered"
    assert d.to_dict() == original
