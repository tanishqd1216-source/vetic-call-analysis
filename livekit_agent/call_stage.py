"""What report_dashboard_state answers.

An agent that tracks its call's stage reports each stage as it reaches it, and
the complaint category comes with the "Resolution Lookup" report. On a live
call on 2026-12-05 the agent went from "Listening" straight to "Offering
Resolution", so that call ended with no category on the calling page or on the
dashboard.

The rule lives here, in code, so the live agent and the test conversations
answer the tool the same way: a report made after "Resolution Lookup" on a call
with no category yet is answered with a request for it, once.

The second rule is about what happens after a report. An answer from a tool
normally sends the model round again to write more, and on a live call that
same day the agent asked "could you share what happened?", reported
"Listening", and then, sent round again, apologised and offered a resolution
before the customer had said a word. So a report made in a reply that already
has words in it is noted without asking for anything more: needs_reply() says
which answers still need the model to carry on.

Standard library only: the test runners import it without the voice stack.
"""
from __future__ import annotations

import re

# The stages that come after the category should have been reported.
_PAST_LOOKUP = ("offering resolution", "wrapping up")

NOTED = "noted"
ASK_FOR_CATEGORY = (
    "noted, but the complaint category has not been reported on this call. Call "
    "report_dashboard_state once more now, with the same phase and with category set to "
    'the matched category name (or "No complaint" if the customer raised none). '
    "Say nothing to the customer about this."
)
# Added to the request when the agent has already spoken in this reply.
THEN_WAIT = " You have already spoken in this turn: after that call, say nothing more and wait for the customer."


def needs_reply(answer: str, already_spoke: bool) -> bool:
    """Whether the model should be sent round again after this answer. Not
    when the report was simply noted and the agent has already said its piece
    this turn: anything more would be said over the customer's turn to speak."""
    return not (already_spoke and answer == NOTED)


def told_to_wait(answer: str) -> bool:
    """Whether this answer asked for the category in a reply that had already
    spoken. The reply that follows it only re-sends the report, so it counts
    as having spoken too: without that, the corrected report would send the
    model round a third time."""
    return answer.endswith(THEN_WAIT)


class StageReports:
    """One call's stage reports."""

    def __init__(self) -> None:
        self.category = ""
        self._asked = False

    def answer(self, phase: str, category: str = "", already_spoke: bool = False) -> str:
        """What the tool tells the agent about this report. `already_spoke` is
        whether the reply the report came in already has words for the customer."""
        if category and category.strip():
            self.category = category.strip()
        if self.category or self._asked or (phase or "").strip().lower() not in _PAST_LOOKUP:
            return NOTED
        self._asked = True
        return ASK_FOR_CATEGORY + (THEN_WAIT if already_spoke else "")


# ── Stages worked out in code ────────────────────────────────────────────────
#
# Reporting stages through report_dashboard_state cost the caller time: on the
# live calls of 2026-12-05 a turn with a stage report made two or three model
# requests one after another before the agent spoke (median wait per call 1.1 s
# before stage tracking, up to 3.6 s after). So an agent with ops_dashboard no
# longer reports its stage. StageTracker works it out from what is said on the
# call and from the tools, and the complaint category comes from a separate
# request made beside the call (stage_category.py), never in the way of a reply.
#
# The stages only move forward:
#   Introduction       until the customer is identified (inbound: the lookup
#                      found them) or the agent invites the story (outbound).
#   Listening          the customer tells what happened.
#   Resolution Lookup  the category is known and the agent has spoken since
#                      Listening began (its acknowledgment).
#   Offering Resolution  the agent says what it will do (an offer, a booking,
#                      an escalation, a refund ...).
#   Wrapping Up        an appointment is booked, or the agent asks whether
#                      there is anything else.

PHASES = ("Introduction", "Listening", "Resolution Lookup", "Offering Resolution", "Wrapping Up")

# Outbound Step 1C: the reason for the call and an invitation to tell it.
_INVITES_STORY = (
    "what happened", "share what", "tell me about", "tell me what", "reaching out",
    "the reason i", "follow up on", "follow-up on", "your feedback", "your recent",
    "your experience", "how was your", "still help",
)
# What the agent says when it offers a resolution (the RESOLUTION LOOKUP TABLE's actions).
_OFFERS_RESOLUTION = (
    "offer", "free opd", "free consultation", "video consultation", "video call",
    "clinic visit", "book", "arrange", "escalat", "raising", "flagging",
    "refund", "re-groom", "regroom", "reschedul", "do-not-disturb", "do not disturb",
    "will follow up", "will review", "sos button",
)
_WRAPS_UP = (
    "anything else", "is there something else", "any other concern", "any other question",
    "is that all",
)
# The inbound agent reads the account back for the caller to confirm ("I have
# your account under Rahul with Bruno, and your last appointment was ...").
# That is not an acknowledgment or an offer.
_READS_BACK_ACCOUNT = ("your account", "is that right", "is that correct", "on your account")
_RESOLUTION_LIMIT = 200


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(p in lowered for p in phrases)


def _offer_sentence(text: str) -> str:
    """The sentence of an agent line that carries the offer, as the calling
    page's one-line resolution."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    chosen = next((s for s in sentences if _has(s, _OFFERS_RESOLUTION)), text.strip())
    return chosen if len(chosen) <= _RESOLUTION_LIMIT else chosen[: _RESOLUTION_LIMIT - 1].rstrip() + "…"


class StageTracker:
    """One call's stage, worked out from the call itself. Each method returns
    whether anything the calling page shows has changed."""

    def __init__(self) -> None:
        self.phase = PHASES[0]
        self.category = ""
        self.resolution = ""
        self._agent_spoke_while_listening = False

    def _at_least(self, phase: str) -> bool:
        return PHASES.index(self.phase) >= PHASES.index(phase)

    def _move_to(self, phase: str) -> bool:
        if self._at_least(phase):
            return False
        self.phase = phase
        return True

    def identified(self) -> bool:
        """The customer lookup found them (inbound)."""
        return self._move_to("Listening")

    def agent_said(self, text: str) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        changed = False
        if self.phase == "Introduction" and _has(text, _INVITES_STORY):
            return self._move_to("Listening")
        if self.phase == "Listening" and _has(text, _READS_BACK_ACCOUNT):
            return False
        if self.phase == "Listening":
            if self.category:
                changed = self._move_to("Resolution Lookup")
            else:
                self._agent_spoke_while_listening = True
        if self.phase == "Resolution Lookup" and _has(text, _OFFERS_RESOLUTION):
            self.resolution = _offer_sentence(text)
            changed = self._move_to("Offering Resolution") or changed
        if self._at_least("Listening") and _has(text, _WRAPS_UP):
            changed = self._move_to("Wrapping Up") or changed
        return changed

    def category_found(self, category: str) -> bool:
        category = (category or "").strip()
        if not category or self.category:
            return False
        self.category = category
        if self.phase == "Listening" and self._agent_spoke_while_listening:
            self._move_to("Resolution Lookup")
        return True

    def booked(self) -> bool:
        """An appointment was booked: the resolution is settled."""
        if not self._at_least("Listening"):
            return False
        return self._move_to("Wrapping Up")
