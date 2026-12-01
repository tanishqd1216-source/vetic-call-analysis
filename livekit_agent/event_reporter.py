"""Best-effort call-event reporting to the ai-call-agent dashboard backend.

Purely additive observability: nothing here reads anything back or affects
call handling. A backend outage, a slow network, or a malformed payload must
never break a live call, so every failure is caught and logged, never raised.

The backend rejects events without a valid company API key, so set
MERIDIAN_API_KEY (see meridian_config.py). Without it calls still run, they
just never appear on the dashboard.
"""

import asyncio
import logging

import httpx

import meridian_config

logger = logging.getLogger("event_reporter")

# Keep strong references to fire-and-forget tasks so they aren't garbage
# collected mid-flight — same pattern already used for background_tasks in
# agent_outbound.py / agent_inbound.py.
_background_tasks: set = set()

# A missing or rejected key would otherwise log on every turn of every call.
_warned: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message)


async def report_event(
    call_id: str,
    direction: str,
    event_type: str,
    payload: dict | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    headers = meridian_config.auth_headers()
    if not headers:
        _warn_once(
            "no_key",
            "event_reporter: MERIDIAN_API_KEY is not set, so call events are not being "
            "reported to the dashboard",
        )
        return

    body = {
        "callId": call_id,
        "direction": direction,
        "eventType": event_type,
        "payload": payload or {},
    }
    try:
        async with httpx.AsyncClient(timeout=3.0, transport=transport) as client:
            response = await client.post(meridian_config.events_url(), json=body, headers=headers)
        if response.status_code in (401, 403):
            _warn_once(
                "rejected_key",
                f"event_reporter: the dashboard rejected MERIDIAN_API_KEY "
                f"(HTTP {response.status_code}); check it is current and has the events:write scope",
            )
        elif response.status_code >= 400:
            logger.warning(
                f"event_reporter: {event_type} for {call_id} was rejected with HTTP {response.status_code}"
            )
    except Exception as e:
        logger.warning(f"event_reporter: failed to report {event_type} for {call_id}: {e}")


def fire_event(call_id: str, direction: str, event_type: str, payload: dict | None = None) -> None:
    """Schedule report_event without blocking the caller. Safe to call from
    both async call sites and the synchronous _on_metrics callback."""
    try:
        loop = asyncio.get_event_loop()
        task = loop.create_task(report_event(call_id, direction, event_type, payload))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    except Exception as e:
        logger.warning(f"event_reporter: could not schedule {event_type} for {call_id}: {e}")
