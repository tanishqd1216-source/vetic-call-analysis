"""Connection settings for the Meridian dashboard backend, shared by
event_reporter.py (call events out) and integrations_loader.py (CRM/MCP
connections in).

MERIDIAN_API_KEY is a per-company key created on the dashboard's Integrations
page. The backend derives the company from it, so this process never has to
say which tenant it belongs to.
"""

import os

DEFAULT_BASE_URL = "http://localhost:4000"


def base_url() -> str:
    return os.environ.get("MERIDIAN_API_URL", DEFAULT_BASE_URL).rstrip("/")


def events_url() -> str:
    # EVENTS_API_URL predates MERIDIAN_API_URL and still wins if set.
    return os.environ.get("EVENTS_API_URL") or f"{base_url()}/api/events"


def integrations_url() -> str:
    return f"{base_url()}/api/agent/integrations"


def api_key() -> str | None:
    key = os.environ.get("MERIDIAN_API_KEY", "").strip()
    return key or None


def auth_headers() -> dict[str, str]:
    key = api_key()
    return {"X-Api-Key": key} if key else {}
