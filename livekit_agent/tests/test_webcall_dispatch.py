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
