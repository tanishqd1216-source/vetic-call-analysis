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
