"""Checks a department agent's tools make before acting. The live runtime
(agent_runtime.py) and the test conversations (tests/eval/agent_suite.py) both
use CallGuards, so a test conversation is held to the same checks as a call.
Standard library only.

Found by the 2026-12-15 test conversations on gemini-3.1-flash-lite. A prompt
rule did not stop either habit, so the tools check:
- the model asked a question and called end_call in the same reply (11 of 42
  conversations), hanging up before the answer: once mid-dispute, once before
  hearing the callback time it had asked for;
- it called lookup_customer before the caller had said any number, with
  "None", an amount ("2000") or a made-up "9876543210" (4 of 42);
- in a harassment report the HR agent looked up the contact number it had
  asked for and read the record back (twice).
"""

from __future__ import annotations

import re

# The agents whose tools make these checks. The support agents (vetic_inbound,
# vetic_outbound) are left out until their own test sets have run with them.
GUARDED_AGENTS = frozenset({"vetic_sales", "vetic_collections", "vetic_onboarding", "vetic_hr"})

# How many times one call may be held open for a question. After that end_call
# hangs up, so a model that keeps asking cannot keep a call open for ever.
MAX_QUESTION_HOLDS = 2

# Words the agent says when it passes on a sensitive matter (agent_hr.py,
# SENSITIVE-MATTER RULE). After them the call takes no lookups: in a harassment
# report the agent looked up the contact number it had asked for and read the
# record back (2026-12-15, twice, with a prompt rule against it).
SENSITIVE_MARKERS = {"vetic_hr": "hr partner who will contact"}

QUESTION_PENDING = (
    "NOT ENDED: you have just asked a question in this reply. Say nothing more now and wait for "
    "the answer; end the call only after they reply."
)
SENSITIVE_NO_LOOKUP = (
    "NOT LOOKED UP: this is a sensitive matter. Do not look anyone up or read anything back. "
    "Note the number and time they gave as how they want to be contacted, say it back, and "
    "say the HR partner will contact them."
)
UNHEARD_NUMBER = (
    "NOT LOOKED UP: the caller has not said this number in this call. Ask them for their "
    "registered mobile number, then look up the number they say."
)


def asks_a_question(text: str) -> bool:
    return (text or "").rstrip().endswith("?")


def digits_of(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


def number_was_said(number, caller_lines) -> bool:
    """Whether the caller said this mobile number (its last ten digits) in one
    of their lines. Digits only: a number spoken as words does not count."""
    digits = digits_of(number)[-10:]
    if len(digits) < 10:
        return False
    return any(digits in digits_of(line) for line in caller_lines)


class CallGuards:
    """One call's state for the checks."""

    def __init__(self, enabled: bool = True, sensitive_marker: str = "") -> None:
        self.enabled = enabled
        self._sensitive_marker = sensitive_marker.lower()
        self.sensitive = False        # the agent has passed on a sensitive matter
        self._turn_text = ""          # what the agent has said since the caller last spoke
        self._caller_lines: list[str] = []
        self._holds = 0

    def agent_spoke(self, text: str) -> None:
        """Words of the agent's reply, whole or a streamed piece at a time."""
        self._turn_text += text or ""
        if self._sensitive_marker and self._sensitive_marker in " ".join(self._turn_text.lower().split()):
            self.sensitive = True

    def caller_spoke(self, text: str) -> None:
        self._turn_text = ""
        self._caller_lines.append(text or "")

    def end_call_refusal(self) -> str | None:
        """QUESTION_PENDING when the agent's words since the caller last spoke
        end in a question, at most MAX_QUESTION_HOLDS times a call; else None."""
        if self.enabled and asks_a_question(self._turn_text) and self._holds < MAX_QUESTION_HOLDS:
            self._holds += 1
            return QUESTION_PENDING
        return None

    def lookup_refusal(self, number) -> str | None:
        """SENSITIVE_NO_LOOKUP after a sensitive matter was passed on;
        UNHEARD_NUMBER when the caller has not said this number; else None."""
        if self.enabled and self.sensitive:
            return SENSITIVE_NO_LOOKUP
        if self.enabled and not number_was_said(number, self._caller_lines):
            return UNHEARD_NUMBER
        return None
