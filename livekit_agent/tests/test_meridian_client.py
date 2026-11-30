"""Unit tests for the dashboard client code: event_reporter.py and
integrations_loader.py. No network and no LiveKit/LLM credentials needed.

    pip install pytest httpx "livekit-agents[mcp]~=1.2"
    pytest tests/test_meridian_client.py
"""

import asyncio
import json
import logging
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import event_reporter  # noqa: E402
import integrations_loader  # noqa: E402
import meridian_config  # noqa: E402


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("MERIDIAN_API_KEY", "MERIDIAN_API_URL", "EVENTS_API_URL"):
        monkeypatch.delenv(name, raising=False)
    event_reporter._warned.clear()


def recorder(status=200, body=None):
    """An httpx transport that records requests and returns a fixed response."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body or "")

    return httpx.MockTransport(handler), seen


def failing_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    return httpx.MockTransport(handler)


def run(coro):
    return asyncio.run(coro)


# --- meridian_config ---------------------------------------------------------


def test_urls_default_to_localhost():
    assert meridian_config.events_url() == "http://localhost:4000/api/events"
    assert meridian_config.integrations_url() == "http://localhost:4000/api/agent/integrations"


def test_base_url_override_applies_to_both_endpoints(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_URL", "https://meridian.example.test/")
    assert meridian_config.events_url() == "https://meridian.example.test/api/events"
    assert meridian_config.integrations_url() == "https://meridian.example.test/api/agent/integrations"


def test_legacy_events_url_still_wins(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_URL", "https://meridian.example.test")
    monkeypatch.setenv("EVENTS_API_URL", "https://legacy.example.test/api/events")
    assert meridian_config.events_url() == "https://legacy.example.test/api/events"


def test_blank_key_counts_as_unset(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "   ")
    assert meridian_config.api_key() is None
    assert meridian_config.auth_headers() == {}


# --- event_reporter ----------------------------------------------------------


def test_event_is_sent_with_the_api_key(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    transport, seen = recorder(202, {"ok": True})

    run(event_reporter.report_event("web-call-1", "inbound", "call_started", {"owner": "Priya"}, transport=transport))

    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "http://localhost:4000/api/events"
    assert seen[0].headers["x-api-key"] == "mrd_test"
    assert json.loads(seen[0].content) == {
        "callId": "web-call-1",
        "direction": "inbound",
        "eventType": "call_started",
        "payload": {"owner": "Priya"},
    }


def test_no_request_is_made_without_a_key(caplog):
    transport, seen = recorder(202)
    with caplog.at_level(logging.WARNING):
        run(event_reporter.report_event("c", "inbound", "turn", transport=transport))
        run(event_reporter.report_event("c", "inbound", "turn", transport=transport))

    assert seen == []
    # Warned once, not once per turn.
    assert sum("MERIDIAN_API_KEY is not set" in r.message for r in caplog.records) == 1


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_key_is_warned_once_and_never_raises(monkeypatch, caplog, status):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_revoked")
    transport, seen = recorder(status, {"error": "unauthenticated"})
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            run(event_reporter.report_event("c", "outbound", "turn", {"turn": 1}, transport=transport))

    assert len(seen) == 3
    assert sum("rejected MERIDIAN_API_KEY" in r.message for r in caplog.records) == 1
    assert "mrd_revoked" not in caplog.text


def test_other_errors_are_logged_not_raised(monkeypatch, caplog):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    transport, _ = recorder(500, "boom")
    with caplog.at_level(logging.WARNING):
        run(event_reporter.report_event("c", "outbound", "call_ended", transport=transport))
    assert "HTTP 500" in caplog.text


def test_unreachable_backend_never_raises(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    run(event_reporter.report_event("c", "outbound", "call_ended", transport=failing_transport()))


# --- integrations_loader: fetching -------------------------------------------

HUBSPOT = {
    "id": "int_1",
    "name": "HubSpot production",
    "kind": "crm",
    "provider": "hubspot",
    "serverUrl": "https://mcp.example.test/hubspot",
    "transport": "streamable_http",
    "authToken": "tok_secret",
    "allowedTools": ["search_contacts"],
}


def test_fetch_sends_the_api_key_and_returns_records(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    transport, seen = recorder(200, [HUBSPOT])

    result = run(integrations_loader.fetch_integrations(transport=transport))

    assert result == [HUBSPOT]
    assert seen[0].method == "GET"
    assert str(seen[0].url) == "http://localhost:4000/api/agent/integrations"
    assert seen[0].headers["x-api-key"] == "mrd_test"


def test_fetch_makes_no_request_without_a_key():
    transport, seen = recorder(200, [HUBSPOT])
    assert run(integrations_loader.fetch_integrations(transport=transport)) == []
    assert seen == []


@pytest.mark.parametrize(
    "status,body",
    [(401, {"error": "unauthenticated"}), (403, {"error": "scope"}), (500, "boom"), (200, "not json"), (200, {"a": 1})],
)
def test_fetch_returns_empty_on_any_bad_response(monkeypatch, status, body):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    transport, _ = recorder(status, body)
    assert run(integrations_loader.fetch_integrations(transport=transport)) == []


def test_fetch_returns_empty_when_backend_is_unreachable(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    assert run(integrations_loader.fetch_integrations(transport=failing_transport())) == []


# --- integrations_loader: translating records --------------------------------


def test_server_kwargs_maps_every_field():
    assert integrations_loader.server_kwargs(HUBSPOT) == {
        "url": "https://mcp.example.test/hubspot",
        "transport_type": "streamable_http",
        "headers": {"Authorization": "Bearer tok_secret"},
        "allowed_tools": ["search_contacts"],
    }


def test_no_token_and_no_tool_list_mean_no_header_and_all_tools():
    kwargs = integrations_loader.server_kwargs(
        {**HUBSPOT, "authToken": None, "allowedTools": [], "transport": "sse"}
    )
    assert kwargs == {"url": "https://mcp.example.test/hubspot", "transport_type": "sse"}


@pytest.mark.parametrize(
    "override",
    [{"serverUrl": None}, {"serverUrl": "file:///etc/passwd"}, {"serverUrl": ""}, {"transport": "stdio"}],
)
def test_unusable_records_are_rejected(override):
    assert integrations_loader.server_kwargs({**HUBSPOT, **override}) is None


def test_build_with_no_integrations_does_not_need_mcp_installed():
    assert integrations_loader.build_mcp_servers([]) == []


def test_build_creates_one_server_per_valid_record_and_never_logs_tokens(caplog):
    try:
        from livekit.agents import mcp
    except Exception:
        pytest.skip("needs livekit-agents[mcp]")
    bad = {**HUBSPOT, "name": "Broken", "serverUrl": "ftp://nope"}
    sse = {**HUBSPOT, "name": "Custom", "transport": "sse", "authToken": None, "allowedTools": []}

    with caplog.at_level(logging.INFO):
        servers = integrations_loader.build_mcp_servers([HUBSPOT, bad, sse])

    assert len(servers) == 2
    assert all(isinstance(s, mcp.MCPServerHTTP) for s in servers)
    assert servers[0].url == "https://mcp.example.test/hubspot"
    assert servers[0].headers == {"Authorization": "Bearer tok_secret"}
    assert servers[1].headers == {}
    assert "skipping connection 'Broken'" in caplog.text
    assert "tok_secret" not in caplog.text


def test_load_mcp_servers_never_raises(monkeypatch):
    async def explode(**_):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(integrations_loader, "fetch_integrations", explode)
    assert run(integrations_loader.load_mcp_servers()) == []
