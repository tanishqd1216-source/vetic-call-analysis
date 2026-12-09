"""Which worker the calling console asks for (webcall_server.agent_dispatch)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import webcall_server  # noqa: E402


def test_each_agent_has_its_own_worker_by_default(monkeypatch):
    monkeypatch.setattr(webcall_server, "CONSOLE_AGENT_WORKER", "")
    assert webcall_server.agent_dispatch("inbound").agent_name == "vetic_inbound"
    assert webcall_server.agent_dispatch("outbound").agent_name == "vetic_outbound"
    assert webcall_server.agent_dispatch(None).agent_name == "vetic_outbound"
    assert webcall_server.agent_dispatch("inbound").metadata == ""


def test_a_shared_worker_is_told_the_agent_and_the_outbound_customer(monkeypatch, tmp_path):
    settings = tmp_path / "agent.env"
    settings.write_text("TEST_CALL_IDENTIFIER='9876543210'\n", encoding="utf-8")
    monkeypatch.setattr(webcall_server, "CONSOLE_AGENT_WORKER", "meridian_agent")
    monkeypatch.setattr(webcall_server, "ENV_PATH", str(settings))

    outbound = webcall_server.agent_dispatch("outbound")
    assert outbound.agent_name == "meridian_agent"
    assert json.loads(outbound.metadata) == {"agent": "vetic_outbound", "customer": "9876543210"}

    # An inbound caller is not known before the call, so no customer is named.
    inbound = webcall_server.agent_dispatch("inbound")
    assert inbound.agent_name == "meridian_agent"
    assert json.loads(inbound.metadata) == {"agent": "vetic_inbound"}


def test_without_a_selected_customer_the_worker_uses_its_own_default(monkeypatch, tmp_path):
    monkeypatch.setattr(webcall_server, "CONSOLE_AGENT_WORKER", "meridian_agent")
    monkeypatch.setattr(webcall_server, "ENV_PATH", str(tmp_path / "missing.env"))
    monkeypatch.delenv("TEST_CALL_IDENTIFIER", raising=False)
    assert json.loads(webcall_server.agent_dispatch("outbound").metadata) == {"agent": "vetic_outbound"}


def test_the_customer_the_page_names_wins_over_the_saved_one(monkeypatch, tmp_path):
    """A hosted console keeps no settings file between requests, so the page
    sends the customer with the call."""
    settings = tmp_path / "agent.env"
    settings.write_text("TEST_CALL_IDENTIFIER='9876543210'\n", encoding="utf-8")
    monkeypatch.setattr(webcall_server, "CONSOLE_AGENT_WORKER", "meridian_agent")
    monkeypatch.setattr(webcall_server, "ENV_PATH", str(settings))

    named = webcall_server.agent_dispatch("outbound", "9000000001")
    assert json.loads(named.metadata) == {"agent": "vetic_outbound", "customer": "9000000001"}
    # Only an id or a phone number gets through.
    odd = webcall_server.agent_dispatch("outbound", '717740", "agent": "vetic_hr')
    assert json.loads(odd.metadata) == {"agent": "vetic_outbound", "customer": "717740agentvetic_hr"}
    # The fixed workers take no metadata, with or without a customer.
    monkeypatch.setattr(webcall_server, "CONSOLE_AGENT_WORKER", "")
    assert webcall_server.agent_dispatch("outbound", "9000000001").metadata == ""


def test_settings_missing_from_the_file_are_shown_from_the_environment(monkeypatch, tmp_path):
    import asyncio

    monkeypatch.setattr(webcall_server, "ENV_PATH", str(tmp_path / "missing.env"))
    monkeypatch.setenv("TEST_CALL_IDENTIFIER", "9876543210")
    monkeypatch.setenv("SARVAM_API_KEY", "not-for-the-page")
    shown = json.loads(asyncio.run(webcall_server.get_config()).body)
    assert shown["TEST_CALL_IDENTIFIER"] == "9876543210"
    assert "SARVAM_API_KEY" not in shown
