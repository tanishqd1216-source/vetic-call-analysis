"""Loads this company's enabled CRM/MCP connections from the Meridian dashboard
and turns them into MCP servers the voice agent can call tools on.

Called once at the start of each call. Like event_reporter.py, it must never
break a call: with no key, no connections, an unreachable backend, or a
missing `mcp` package it returns an empty list and the call runs exactly as it
would have without this module.

Connections are managed on the dashboard's Integrations page. Tokens arrive
decrypted over this one authenticated request and are never logged.
"""

import logging
from typing import Any

import httpx

import meridian_config

logger = logging.getLogger("integrations_loader")

FETCH_TIMEOUT_SECONDS = 3.0
SUPPORTED_TRANSPORTS = ("streamable_http", "sse")


async def fetch_integrations(
    *, transport: httpx.AsyncBaseTransport | None = None
) -> list[dict[str, Any]]:
    """Return the raw connection records, or [] on any failure."""
    headers = meridian_config.auth_headers()
    if not headers:
        return []

    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS, transport=transport) as client:
            response = await client.get(meridian_config.integrations_url(), headers=headers)
    except Exception as e:
        logger.warning(f"integrations_loader: could not reach the dashboard: {e}")
        return []

    if response.status_code in (401, 403):
        logger.warning(
            f"integrations_loader: the dashboard rejected MERIDIAN_API_KEY "
            f"(HTTP {response.status_code}); check it has the integrations:read scope"
        )
        return []
    if response.status_code != 200:
        logger.warning(f"integrations_loader: unexpected HTTP {response.status_code} from the dashboard")
        return []

    try:
        data = response.json()
    except ValueError:
        logger.warning("integrations_loader: the dashboard returned a non-JSON response")
        return []
    if not isinstance(data, list):
        logger.warning("integrations_loader: the dashboard returned an unexpected payload")
        return []
    return [item for item in data if isinstance(item, dict)]


def server_kwargs(integration: dict[str, Any]) -> dict[str, Any] | None:
    """Translate one connection record into MCPServerHTTP keyword arguments.
    Returns None for a record that cannot be used."""
    url = integration.get("serverUrl")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None

    transport_type = integration.get("transport") or "streamable_http"
    if transport_type not in SUPPORTED_TRANSPORTS:
        return None

    kwargs: dict[str, Any] = {"url": url, "transport_type": transport_type}

    token = integration.get("authToken")
    if isinstance(token, str) and token:
        kwargs["headers"] = {"Authorization": f"Bearer {token}"}

    # An empty list on the dashboard means "every tool"; MCPServerHTTP spells
    # that as allowed_tools=None.
    tools = integration.get("allowedTools")
    if isinstance(tools, list) and tools:
        kwargs["allowed_tools"] = [str(t) for t in tools]

    return kwargs


def build_mcp_servers(integrations: list[dict[str, Any]]) -> list:
    if not integrations:
        return []

    try:
        from livekit.agents import mcp
    except Exception as e:
        logger.warning(
            f"integrations_loader: {len(integrations)} connection(s) configured but MCP support is "
            f"unavailable ({e}); install livekit-agents[mcp]"
        )
        return []

    servers = []
    for integration in integrations:
        name = integration.get("name", "<unnamed>")
        kwargs = server_kwargs(integration)
        if kwargs is None:
            logger.warning(f"integrations_loader: skipping connection {name!r}: invalid URL or transport")
            continue
        try:
            servers.append(mcp.MCPServerHTTP(**kwargs))
            logger.info(f"integrations_loader: loaded connection {name!r} ({integration.get('provider')})")
        except Exception as e:
            logger.warning(f"integrations_loader: skipping connection {name!r}: {e}")
    return servers


async def load_mcp_servers() -> list:
    """The one call the agents make. Never raises."""
    try:
        return build_mcp_servers(await fetch_integrations())
    except Exception as e:
        logger.warning(f"integrations_loader: failed to load connections: {e}")
        return []
