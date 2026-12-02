"""Works out which AgentDefinition a call runs.

Order of preference:

  1. The version this company has published on the Meridian dashboard, fetched
     with MERIDIAN_API_KEY at the start of the call.
  2. The definition built into this repository (agent_outbound.py /
     agent_inbound.py).

Nothing is published until someone publishes it (tools/sync_agent_definitions.py
or the dashboard API), so by default every call runs the built-in definition.
Like event_reporter.py, this must never break a call: with no key, an
unreachable backend, or a published definition this runtime cannot read, it
falls back to the built-in one and says so in the log.

Set AGENT_DEFINITIONS=local to ignore the dashboard entirely.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
from dataclasses import dataclass
from typing import Any

import httpx

import meridian_config
from agent_definition import AgentDefinition, DefinitionError

logger = logging.getLogger("definition_loader")

FETCH_TIMEOUT_SECONDS = 3.0

# Built-in definitions, by agent key -> the module whose DEFINITION holds it.
# Imported on demand: those modules pull in the whole speech stack.
BUILTIN_MODULES = {
    "vetic_outbound": "agent_outbound",
    "vetic_inbound": "agent_inbound",
    "vetic_sales": "agent_sales",
    "vetic_collections": "agent_collections",
    "vetic_onboarding": "agent_onboarding",
    "vetic_hr": "agent_hr",
}

_warned: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message)


@dataclass(frozen=True)
class ResolvedDefinition:
    definition: AgentDefinition
    source: str  # "builtin" | "dashboard"
    version: int | None  # the dashboard's version number; None for built-in
    sha256: str


def builtin_definition(key: str) -> AgentDefinition | None:
    module_name = BUILTIN_MODULES.get(key)
    if module_name is None:
        return None
    return importlib.import_module(module_name).DEFINITION


def definition_url(key: str) -> str:
    return f"{meridian_config.base_url()}/api/agent/definitions/{key}"


def use_dashboard() -> bool:
    return os.environ.get("AGENT_DEFINITIONS", "").strip().lower() != "local"


def agent_key_for_job(ctx) -> str:
    """Which agent a job is for, for a worker that serves more than one. The
    dispatcher names it in the job metadata ({"agent": "vetic_outbound"});
    AGENT_KEY is the fallback for a worker pinned to a single agent."""
    raw = getattr(getattr(ctx, "job", None), "metadata", None)
    if raw:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("agent"):
            return str(data["agent"])
    key = os.environ.get("AGENT_KEY", "").strip()
    if key:
        return key
    raise LookupError(
        'this job does not say which agent to run: put {"agent": "<key>"} in the '
        "dispatch metadata or set AGENT_KEY"
    )


async def fetch_published(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any] | None:
    """The dashboard's active version record for this agent, or None if there
    is none or it cannot be read."""
    headers = meridian_config.auth_headers()
    if not headers:
        return None

    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS, transport=transport) as client:
            response = await client.get(definition_url(key), headers=headers)
    except Exception as e:
        logger.warning(f"definition_loader: could not reach the dashboard: {e}")
        return None

    if response.status_code == 404:
        return None  # nothing published for this agent
    if response.status_code in (401, 403):
        _warn_once(
            "rejected_key",
            f"definition_loader: the dashboard rejected MERIDIAN_API_KEY (HTTP {response.status_code}) "
            "when reading agent definitions; it needs the agents:read scope. Using built-in definitions.",
        )
        return None
    if response.status_code != 200:
        logger.warning(f"definition_loader: unexpected HTTP {response.status_code} from the dashboard")
        return None

    try:
        data = response.json()
    except ValueError:
        logger.warning("definition_loader: the dashboard returned a non-JSON response")
        return None
    if not isinstance(data, dict) or not isinstance(data.get("definition"), dict):
        logger.warning("definition_loader: the dashboard returned an unexpected payload")
        return None
    return data


async def resolve_definition(
    key: str,
    *,
    builtin: AgentDefinition | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ResolvedDefinition:
    if builtin is None:
        builtin = builtin_definition(key)

    if use_dashboard():
        record = await fetch_published(key, transport=transport)
        if record is not None:
            try:
                definition = AgentDefinition.from_dict(record["definition"])
                if definition.key != key:
                    raise DefinitionError(f"it is for agent {definition.key!r}, not {key!r}")
            except DefinitionError as e:
                logger.warning(
                    f"definition_loader: ignoring the published definition for {key}: {e}"
                    + ("; using the built-in one" if builtin is not None else "")
                )
            else:
                version = record.get("version")
                return ResolvedDefinition(
                    definition=definition,
                    source="dashboard",
                    version=version if isinstance(version, int) else None,
                    sha256=definition.content_hash(),
                )

    if builtin is None:
        raise LookupError(f"no agent definition found for {key!r}")
    return ResolvedDefinition(definition=builtin, source="builtin", version=None, sha256=builtin.content_hash())
