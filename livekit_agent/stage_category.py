"""The complaint category of a live call, worked out beside the call.

The calling page shows the category of the customer's complaint. The agent
used to report it through report_dashboard_state, which cost a model request
in the way of its reply (see call_stage.py). Now, after each customer line
until a category is found, a separate small request reads what the customer
has said against the agent's own RESOLUTION LOOKUP TABLE and names the
category. It runs beside the call: the agent's reply never waits for it.

Requests per call: one per customer line from the moment the customer can
have told their concern, until a category is found, at most MAX_ATTEMPTS.
"""
from __future__ import annotations

import asyncio
import logging

import llm_provider

MAX_ATTEMPTS = 6
NONE = "NONE"
# The everyday model of the chosen provider (llm_provider swaps the OpenAI name).
MODEL = "gpt-4o-mini"
_REPLY_TOKENS = 60

_TABLE_START = "RESOLUTION LOOKUP TABLE"
_TABLE_ENDS = ("AFTER OFFERING THE RESOLUTION", "\n   ---")

_INSTRUCTIONS = """You label customer service calls for a pet-care company.
Below is the company's table of complaint categories, then what the customer has said on the call so far.
Answer with the category that matches the customer's complaint, written exactly as the table names it, and nothing else:
- for an entry that starts "CATEGORY:", the text after "CATEGORY: " up to the end of that line;
- for an entry under QUICK ESCALATIONS, the team name and the issue, for example "CLINIC OPERATIONS team: Staff rude";
- "DEFAULT" if the customer has described a problem that matches nothing in the table.
Answer NONE if the customer has not yet said what their problem is.

TABLE:
"""


def resolution_table(call_flow: str) -> str:
    """The RESOLUTION LOOKUP TABLE part of an agent's call flow, or "" when it
    has none (then there is no category to find)."""
    start = call_flow.find(_TABLE_START)
    if start < 0:
        return ""
    ends = [i for i in (call_flow.find(marker, start) for marker in _TABLE_ENDS) if i > start]
    return call_flow[start: min(ends) if ends else len(call_flow)].strip()


def clean_answer(answer: str) -> str:
    """The category as the calling page shows it, or "" for no category yet."""
    text = (answer or "").strip().strip('"').strip()
    if text.lower().startswith("category:"):
        text = text[len("category:"):].strip()
    if not text or text.upper().rstrip(".") == NONE:
        return ""
    if text.upper().startswith("DEFAULT"):
        return "Other"
    # The home-delivery entry carries a long note after its name.
    return text.split(" (this category")[0].strip()[:160]


def request_messages(table: str, customer_lines: list[str]) -> list[dict]:
    said = "\n".join(f"- {line}" for line in customer_lines if line.strip())
    return [
        {"role": "system", "content": _INSTRUCTIONS + table},
        {"role": "user", "content": "The customer has said:\n" + (said or "(nothing yet)")},
    ]


def _ask(table: str, customer_lines: list[str]) -> str:
    model = llm_provider.resolve_model(MODEL)
    client = llm_provider.chat_client()
    response = client.chat.completions.create(
        model=model,
        messages=request_messages(table, customer_lines),
        max_tokens=llm_provider.reply_allowance(MODEL, _REPLY_TOKENS),
        **llm_provider.request_options(MODEL),
    )
    return clean_answer(response.choices[0].message.content or "")


class CategoryFinder:
    """Finds one call's category, one request at a time, off the reply path.
    `on_found(category)` is called once, on the event loop."""

    def __init__(self, call_flow: str, on_found, log: logging.Logger, ask=_ask) -> None:
        self._table = resolution_table(call_flow)
        self._on_found = on_found
        self._log = log
        self._ask = ask
        self._lines: list[str] = []
        self._attempts = 0
        self._running: asyncio.Task | None = None
        self._again = False
        self.found = ""

    @property
    def active(self) -> bool:
        return bool(self._table) and not self.found and self._attempts < MAX_ATTEMPTS

    def heard(self, line: str, *, look: bool = True) -> None:
        """A customer line. With `look` False it is only remembered (the
        customer cannot have told their concern yet)."""
        if line and line.strip():
            self._lines.append(line.strip())
        if not look or not self.active:
            return
        if self._running and not self._running.done():
            self._again = True  # look once more, with this line, when the request in flight returns
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # not on a call (a test without one)
            return
        self._running = loop.create_task(self._look())

    async def _look(self) -> None:
        while self.active:
            self._again = False
            self._attempts += 1
            try:
                category = await asyncio.to_thread(self._ask, self._table, list(self._lines))
            except Exception as e:  # the call goes on without a category
                self._log.warning("category request failed: %s", e)
                category = ""
            self._log.info("category request %d -> %r", self._attempts, category or NONE)
            if category:
                self.found = category
                self._on_found(category)
                return
            if not self._again:
                return
