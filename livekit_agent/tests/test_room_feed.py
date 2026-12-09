"""What the agent sends to the calling page through the call (room_feed.py)."""
import asyncio
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import room_feed  # noqa: E402

LOG = logging.getLogger("test")


class Participant:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def set_attributes(self, attributes):
        if self.fail:
            raise RuntimeError("room closed")
        self.sent.append(attributes)


class Room:
    def __init__(self, participant):
        self.local_participant = participant


def send(room, name, value):
    async def run():
        room_feed.publish(room, name, value, LOG)
        await asyncio.sleep(0.01)

    asyncio.run(run())


def test_a_latency_row_has_the_shape_the_console_answers_with():
    row = room_feed.latency_row(timestamp="2026-12-09 14:00:00", call_id="web-call-1", turn=3, speech_id="speech_x",
                                eou=0.6832, transcription=0.67, llm=1.0204, tts=0.3219, input_tokens=8090, output_tokens=59)
    assert row == {
        "t": "2026-12-09 14:00:00", "call_id": "web-call-1", "turn": 3, "id": "speech_x",
        "eou": 0.683, "tr": 0.67, "llm": 1.02, "tts": 0.322, "total": 2.026, "bucket": "acceptable",
        "in_tok": 8090, "out_tok": 59,
    }
    assert [room_feed.latency_bucket(v) for v in (0.5, 1.0, 2.5, 5.0)] == ["instant", "acceptable", "sluggish", "broken"]


def test_the_state_goes_out_as_one_attribute_on_the_agents_own_participant():
    agent = Participant()
    state = {"active": True, "phase": "Listening", "category": "", "updated_at": "2026-12-09T14:00:00"}
    send(Room(agent), room_feed.STATE_ATTRIBUTE, state)
    assert len(agent.sent) == 1
    assert json.loads(agent.sent[0]["meridian.call_state"]) == state


def test_a_failed_send_never_reaches_the_call():
    send(Room(Participant(fail=True)), room_feed.STATE_ATTRIBUTE, {"phase": "Ended"})  # room already closed
    send(object(), room_feed.STATE_ATTRIBUTE, {"phase": "Ended"})                      # no participant at all
    room_feed.publish(Room(Participant()), room_feed.STATE_ATTRIBUTE, {}, LOG)           # no running loop
