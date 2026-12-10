"""The call's live state and each turn's latency, sent to the calling page
through the call itself.

On one machine the agent writes these to files and the console reads them back
for the page. Where the agent and the console run apart and share no disk (the
agent as a Vercel daemon, the console as a function), that path does not
exist. So the agent also puts them on its own participant in the call's room,
as attributes, and the page reads them from the room it is already in:

    meridian.call_state   the same dictionary as dashboard_state*.json
    meridian.latency      the latest turn's latency row, in the shape the
                          console's /api/latency_live returns its rows

Only people in the room see them, and the page is the only one there. Nothing
is read back: this never changes the call.
"""
from __future__ import annotations

import asyncio
import json
import logging

STATE_ATTRIBUTE = "meridian.call_state"
LATENCY_ATTRIBUTE = "meridian.latency"

_pending: set = set()


def latency_bucket(total: float) -> str:
    """The same bands as the console's latency page."""
    if total < 1.0:
        return "instant"
    if total < 2.5:
        return "acceptable"
    if total < 5.0:
        return "sluggish"
    return "broken"


def latency_row(*, timestamp: str, call_id: str, turn: int, speech_id: str, eou: float, transcription: float,
                llm: float, tts: float, input_tokens: int, output_tokens: int) -> dict:
    total = eou + llm + tts
    return {
        "t": timestamp, "call_id": call_id, "turn": turn, "id": speech_id,
        "eou": round(eou, 3), "tr": round(transcription, 3), "llm": round(llm, 3), "tts": round(tts, 3),
        "total": round(total, 3), "bucket": latency_bucket(total),
        "in_tok": int(input_tokens), "out_tok": int(output_tokens),
    }


def publish(room, name: str, value: dict, log: logging.Logger) -> None:
    """Set one attribute on the agent's own participant, without waiting for it
    and without ever raising: the page going without an update must not touch
    the call."""
    try:
        participant = room.local_participant
        task = asyncio.get_event_loop().create_task(_set(participant, name, json.dumps(value), log))
        _pending.add(task)
        task.add_done_callback(_pending.discard)
    except Exception as e:  # no room yet, no running loop, a test double
        log.debug("room feed: could not send %s: %s", name, e)


async def _set(participant, name: str, value: str, log: logging.Logger) -> None:
    try:
        await participant.set_attributes({name: value})
    except Exception as e:
        log.debug("room feed: %s was not delivered: %s", name, e)
