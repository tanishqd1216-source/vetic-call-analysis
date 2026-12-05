"""What report_dashboard_state answers.

An agent that tracks its call's stage reports each stage as it reaches it, and
the complaint category comes with the "Resolution Lookup" report. On a live
call on 2026-12-05 the agent went from "Listening" straight to "Offering
Resolution", so that call ended with no category on the calling page or on the
dashboard.

The rule lives here, in code, so the live agent and the test conversations
answer the tool the same way: a report made after "Resolution Lookup" on a call
with no category yet is answered with a request for it, once.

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


class StageReports:
    """One call's stage reports."""

    def __init__(self) -> None:
        self.category = ""
        self._asked = False

    def answer(self, phase: str, category: str = "") -> str:
        """What the tool tells the agent about this report."""
        if category and category.strip():
            self.category = category.strip()
        if self.category or self._asked or (phase or "").strip().lower() not in _PAST_LOOKUP:
            return NOTED
        self._asked = True
        return ASK_FOR_CATEGORY
