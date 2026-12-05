"""The automatic call reviewer, with a fake dashboard and fake models: no
network, no credentials.

    pytest tests/test_call_reviewer.py
"""

import json
import os
import sys
import types

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import call_reviewer as reviewer  # noqa: E402

RULES = {"NO_ETA": "Never give a timeframe.", "ZERO_REFUND": "No refunds except pet death.", "EMPATHY": "Acknowledge feelings."}

CALL = {
    "callId": "web-call-1",
    "direction": "inbound",
    "transcript": [
        {"role": "agent", "text": "Hello, how can I help?"},
        {"role": "caller", "text": "My number is [number]. My dog has a rash."},
        {"role": "agent", "text": "I understand that is upsetting. I have booked a free clinic visit."},
    ],
}

SUMMARY = {
    "summary": "The caller reported a rash; a free clinic visit was booked.",
    "sentiment": "Positive",
    "resolved": "yes",
}
GRADES = {"rule_results": [
    {"rule": "NO_ETA", "result": "PASS", "reason": "No timeframe given."},
    {"rule": "ZERO_REFUND", "result": "N/A", "reason": "No refund came up."},
    {"rule": "EMPATHY", "result": "FAIL", "reason": "Too brief."},
]}


class FakeModel:
    """Answers each request from a queue and records what it was asked."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        content = answer if isinstance(answer, str) else json.dumps(answer)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=content))])


class FakeDashboard:
    def __init__(self, queue=(), claim_status=None):
        self.queue = list(queue)
        self.claim_status = claim_status
        self.reports = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/agent/reviews/")
        if path == "claim":
            if self.claim_status:
                return httpx.Response(self.claim_status)
            return httpx.Response(200, json=self.queue.pop(0)) if self.queue else httpx.Response(204)
        self.reports.append((path, json.loads(request.content), request.headers.get("x-api-key")))
        return httpx.Response(200, json={"ok": True})


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    monkeypatch.setenv("MERIDIAN_API_URL", "http://dashboard.test")


def dashboard_for(fake):
    return reviewer.Dashboard(httpx.Client(transport=httpx.MockTransport(fake.handler)))


def test_the_cheap_model_summarises_and_the_strong_model_grades():
    fake = FakeDashboard(queue=[CALL])
    model = FakeModel([SUMMARY, GRADES])

    assert reviewer.serve(dashboard_for(fake), model, once=True, rules=RULES) == 1

    [(call_id, body, key)] = fake.reports
    assert (call_id, key) == ("web-call-1", "mrd_test")
    assert body == {
        "status": "done",
        "model": "gpt-4o-mini (summary), gpt-5 (rules)",
        "summary": "The caller reported a rash; a free clinic visit was booked.",
        "sentiment": "positive",
        "resolved": "yes",
        "ruleResults": [
            {"rule": "NO_ETA", "result": "PASS", "reason": "No timeframe given."},
            {"rule": "ZERO_REFUND", "result": "N/A", "reason": "No refund came up."},
            {"rule": "EMPATHY", "result": "FAIL", "reason": "Too brief."},
        ],
    }

    summary_request, rules_request = model.requests
    assert summary_request["model"] == "gpt-4o-mini" and summary_request["temperature"] == 0
    assert "RULE NO_ETA" not in summary_request["messages"][1]["content"]
    assert "CALLER: My number is [number]. My dog has a rash." in summary_request["messages"][1]["content"]

    # The grading model is a reasoning model, which only accepts its default temperature.
    assert rules_request["model"] == "gpt-5" and "temperature" not in rules_request
    prompt = rules_request["messages"][1]["content"]
    assert "RULE NO_ETA:\nNever give a timeframe." in prompt
    assert "AGENT: Hello, how can I help?" in prompt
    assert all(r["response_format"] == {"type": "json_object"} for r in model.requests)


def test_grading_can_run_on_a_different_provider_from_the_summary(monkeypatch):
    """JUDGE_LLM_PROVIDER: the model that held the call does not grade it."""
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("JUDGE_LLM_PROVIDER", "groq")
    fake = FakeDashboard(queue=[CALL])
    everyday, grader = FakeModel([SUMMARY]), FakeModel([GRADES])

    reviewer.serve(dashboard_for(fake), everyday, once=True, rules=RULES, grader=grader)

    [(_, body, _)] = fake.reports
    assert body["status"] == "done"
    assert body["model"] == "gemini-3.5-flash-lite (summary), openai/gpt-oss-120b (rules)"
    assert [r["model"] for r in everyday.requests] == ["gemini-3.5-flash-lite"]
    [rules_request] = grader.requests
    assert rules_request["model"] == "openai/gpt-oss-120b"
    assert "RULE NO_ETA" in rules_request["messages"][1]["content"]
    assert [r["result"] for r in body["ruleResults"]] == ["PASS", "N/A", "FAIL"]


@pytest.mark.parametrize("answer", [RuntimeError("Request too large: limit 8000"), "the grader rambled"])
def test_a_call_the_grading_provider_cannot_take_is_graded_on_the_main_one(monkeypatch, answer):
    """Otherwise a call too long for the grading provider's plan would fail its
    review every time it was handed out."""
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("JUDGE_LLM_PROVIDER", "groq")
    fake = FakeDashboard(queue=[CALL])
    everyday, grader = FakeModel([SUMMARY, GRADES]), FakeModel([answer])

    reviewer.serve(dashboard_for(fake), everyday, once=True, rules=RULES, grader=grader)

    [(_, body, _)] = fake.reports
    assert body["status"] == "done"
    assert body["model"] == "gemini-3.5-flash-lite (summary), gemini-3.5-flash-lite (rules; groq failed)"
    assert [r["model"] for r in everyday.requests] == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]
    assert [r["result"] for r in body["ruleResults"]] == ["PASS", "N/A", "FAIL"]


def reviewed(call, summary):
    """The review reported for `call` when the summary model answers `summary`,
    and what that model was asked."""
    fake = FakeDashboard(queue=[call])
    model = FakeModel([summary, GRADES])
    reviewer.serve(dashboard_for(fake), model, once=True, rules=RULES)
    [(_, body, _)] = fake.reports
    return body, model.requests[0]["messages"][0]["content"]


def test_an_inbound_call_is_categorised_from_what_the_caller_said():
    body, asked = reviewed(CALL, {**SUMMARY, "category": "grooming related issue"})
    # Reported spelled as in the list, whatever case the model used.
    assert body["status"] == "done" and body["category"] == "Grooming Related Issue"
    assert '"resolved": "...", "category": "..."}' in asked
    assert "judged from what the CALLER said" in asked
    assert all(f"- {name}: " in asked for name in reviewer.CATEGORIES)


@pytest.mark.parametrize("answer", ["no reason given", "No reason given", "none", "", None, "Something the model made up"])
def test_a_call_is_left_without_a_category_rather_than_given_a_guessed_one(answer):
    """The caller never said why they were calling, or the model answered with
    a name that is not in the list. The rest of the review still stands."""
    body, _ = reviewed(CALL, {**SUMMARY, "category": answer})
    assert body["status"] == "done" and body["sentiment"] == "positive"
    assert "category" not in body


def test_an_outbound_call_is_not_categorised():
    body, asked = reviewed({**CALL, "direction": "outbound"}, {**SUMMARY, "category": "Grooming Related Issue"})
    assert body["status"] == "done" and "category" not in body
    assert "category" not in asked
    assert asked == reviewer.SUMMARY_SYSTEM_PROMPT


def test_the_category_list_is_the_support_taxonomy():
    """Every category in the stress-test taxonomy can be chosen, under the
    same name, so the dashboard and the eval fixtures agree. The taxonomy's
    three test-only labels are not categories a call is filed under."""
    import re

    with open(os.path.join(ROOT, "tests", "stress_test.md"), encoding="utf-8") as f:
        rows = re.findall(r"^\| \d+ \|[^|]*\|([^|]*)\|", f.read(), flags=re.MULTILINE)
    taxonomy = {row.strip() for row in rows}
    assert len(rows) == 100
    test_only = {"Out of scope", "Unclear/Dropped call", "Home_Delivery / Payment Related issue"}
    assert taxonomy - test_only == set(reviewer.CATEGORIES) - {"Other"}
    assert reviewer.NO_CATEGORY not in {name.lower() for name in reviewer.CATEGORIES}


def test_a_rule_the_model_skipped_is_recorded_as_not_graded():
    raw = json.dumps({"rule_results": [
        {"rule": "NO_ETA", "result": "fail", "reason": "Said two days."},
        {"rule": "MADE_UP_RULE", "result": "FAIL", "reason": "x"},
        {"rule": "EMPATHY", "result": "maybe", "reason": "?"},
    ]})
    assert reviewer.parse_rule_results(raw, RULES) == [
        {"rule": "NO_ETA", "result": "FAIL", "reason": "Said two days."},
        {"rule": "ZERO_REFUND", "result": "N/A", "reason": "Not graded by the reviewer."},
        {"rule": "EMPATHY", "result": "N/A", "reason": "?"},
    ]


@pytest.mark.parametrize("answers, message", [
    (["not json at all"], "JSON"),
    ([{**SUMMARY, "summary": ""}], "summary"),
    ([{**SUMMARY, "sentiment": "ecstatic"}], "sentiment"),
    ([{**SUMMARY, "resolved": "sort of"}], "resolution"),
    ([SUMMARY, "the grader rambled"], "JSON"),
    ([SUMMARY, {"verdict": "fine"}], "rule_results"),
    ([SUMMARY, RuntimeError("grader timed out")], "grader timed out"),
])
def test_an_unusable_answer_from_either_model_fails_the_whole_review(answers, message):
    """A failed review is handed out again later, so a summary is never stored
    with grades missing."""
    fake = FakeDashboard(queue=[CALL])
    reviewer.serve(dashboard_for(fake), FakeModel(answers), once=True, rules=RULES)
    [(_, body, _)] = fake.reports
    assert body["status"] == "failed" and message in body["error"]
    assert "summary" not in body


def test_a_model_error_does_not_stop_the_reviewer():
    fake = FakeDashboard(queue=[CALL, {**CALL, "callId": "web-call-2"}])
    model = FakeModel([RuntimeError("rate limited"), SUMMARY, GRADES])

    def sleep(seconds):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        reviewer.serve(dashboard_for(fake), model, rules=RULES, sleep=sleep)
    assert [(c, b["status"]) for c, b, _ in fake.reports] == [("web-call-1", "failed"), ("web-call-2", "done")]
    assert "rate limited" in fake.reports[0][1]["error"]


def test_a_call_where_the_caller_never_spoke_is_reviewed_without_any_model():
    silent = {"callId": "web-call-silent", "direction": "inbound", "transcript": [
        {"role": "agent", "text": "Hello, how can I help?"},
        {"role": "agent", "text": "Hello? Are you still there?"},
        {"role": "agent", "text": "Goodbye."},
    ]}
    fake = FakeDashboard(queue=[silent])
    model = FakeModel([])
    reviewer.serve(dashboard_for(fake), model, once=True, rules=RULES)
    assert model.requests == []
    [(_, body, _)] = fake.reports
    assert body["status"] == "done"
    assert (body["sentiment"], body["resolved"]) == ("neutral", "unclear")
    assert body["summary"] == "The caller did not say anything. The agent spoke 3 lines and ended the call."
    assert {r["result"] for r in body["ruleResults"]} == {"N/A"}


def test_nothing_to_review_returns_immediately_with_once():
    fake = FakeDashboard()
    assert reviewer.serve(dashboard_for(fake), FakeModel([]), once=True, rules=RULES) == 0


@pytest.mark.parametrize("status, message", [(401, "rejected"), (403, "calls:review")])
def test_a_refused_key_stops_the_reviewer_with_a_clear_message(status, message):
    with pytest.raises(SystemExit, match=message):
        reviewer.serve(dashboard_for(FakeDashboard(claim_status=status)), FakeModel([]), once=True, rules=RULES)


def test_the_real_rubric_loads_and_every_rule_has_text():
    rules = reviewer.load_rules()
    assert len(rules) >= 10
    assert all(isinstance(text, str) and text.strip() for text in rules.values())
    assert "NO_ETA" in rules and "ZERO_REFUND" in rules


def test_long_transcripts_are_cut_short():
    text = reviewer.transcript_text([{"role": "caller", "text": "x" * 70_000}])
    assert len(text) < 61_000 and text.endswith("[transcript cut short for review]")
