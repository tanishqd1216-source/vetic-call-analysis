"""The Agent Studio test runner, with a fake dashboard and a fake eval harness:
no network, no LLM, no credentials.

    pytest tests/test_simulation_runner.py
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

import simulation_runner as runner  # noqa: E402


def definition(**overrides) -> dict:
    data = {
        "key": "vetic_outbound",
        "name": "Draft",
        "direction": "outbound",
        "prompt": {"base_rules": "DRAFT RULES", "call_flow": "DRAFT FLOW"},
        "greeting": {"anonymous": "Hello."},
        "goodbye": {"normal": "Bye.", "normal_named": "Bye, {name}.", "silence": "Bye.", "silence_named": "Bye, {name}."},
        "stt": {"prompt": "yes, no"},
        "turn_taking": {"endpointing_max_delay": 1.5},
        "tools": ["end_call", "search_knowledge_base"],
    }
    data.update(overrides)
    return data


def claimed(**overrides) -> dict:
    run = {"id": "run-1", "agentKey": "vetic_outbound", "definition": definition(), "caseIds": [], "caseLimit": None}
    run.update(overrides)
    return run


class FakeDashboard:
    """Answers the runner's requests and records what it was sent."""

    def __init__(self, queue=(), stop_after_cases=None, claim_status=None):
        self.queue = list(queue)
        self.requests = []
        self.stop_after_cases = stop_after_cases
        self.claim_status = claim_status
        self.cases_seen = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/agent/simulations/")
        body = json.loads(request.content or b"{}")
        self.requests.append((path, body, request.headers.get("x-api-key")))
        if path == "claim":
            if self.claim_status:
                return httpx.Response(self.claim_status, json={"error": "nope"})
            if not self.queue:
                return httpx.Response(204)
            return httpx.Response(200, json=self.queue.pop(0))
        if path.endswith("/cases"):
            if self.stop_after_cases is not None and self.cases_seen >= self.stop_after_cases:
                return httpx.Response(409, json={"error": "run is cancelled"})
            self.cases_seen += 1
            return httpx.Response(201, json={"ok": True})
        return httpx.Response(200, json={"ok": True})

    def sent(self, suffix: str) -> list[dict]:
        return [body for path, body, _ in self.requests if path.endswith(suffix)]


def fake_harness(case_ids=("case-a", "case-b", "case-c"), verdicts=None, raising=()):
    seen = []

    def run_case(case, direction, base_rules, call_flow):
        if case["id"] in raising:
            raise RuntimeError("model unavailable")
        # What the simulated agent would be given as its system prompt.
        prompt = harness.build_system_prompt(direction, base_rules, call_flow, "RECORD", "Kavita")
        seen.append({"case": case["id"], "direction": direction, "prompt": prompt})
        verdict = (verdicts or {}).get(case["id"], "PASS")
        return {
            "case_id": case["id"], "direction": direction, "case_type": case.get("type"),
            "verdict": verdict, "violated_rules": ["NO_ETA"] if verdict == "FAIL" else [],
            "judge_reasoning": "[]", "transcript": "AARYA: Hello.", "turn_count": 3,
            "input_tokens": 10, "output_tokens": 5, "latency_ms": 1234,
        }

    harness = types.SimpleNamespace(
        KB_SUFFIX="\n\nKB",
        load_golden_set=lambda direction: [{"id": c, "type": "taxonomy"} for c in case_ids],
        build_system_prompt=lambda *a, **k: "PROMPT FROM THE REPOSITORY",
        run_case=run_case,
        seen=seen,
    )
    return harness


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_test")
    monkeypatch.setenv("MERIDIAN_API_URL", "http://dashboard.test")


def dashboard_for(fake: FakeDashboard) -> runner.Dashboard:
    return runner.Dashboard(httpx.Client(transport=httpx.MockTransport(fake.handler)))


def test_plays_every_case_against_the_draft_and_reports_each_one():
    fake = FakeDashboard()
    harness = fake_harness(verdicts={"case-b": "FAIL"})

    outcome = runner.serve_run(dashboard_for(fake), claimed(), harness=harness, workers=1)

    assert outcome == "completed"
    assert fake.sent("/progress") == [{"totalCases": 3}]
    reported = {c["caseId"]: c for c in fake.sent("/cases")}
    assert set(reported) == {"case-a", "case-b", "case-c"}
    assert reported["case-b"] == {
        "caseId": "case-b", "caseType": "taxonomy", "verdict": "FAIL", "violatedRules": ["NO_ETA"],
        "reasoning": "[]", "transcript": "AARYA: Hello.", "turnCount": 3, "latencyMs": 1234,
    }
    assert fake.sent("/finish") == [{"status": "completed"}]
    assert all(key == "mrd_test" for _, _, key in fake.requests)
    # The simulated agent was given the DRAFT's prompt, not the repository's.
    assert {s["prompt"] for s in harness.seen} == {"DRAFT RULES\n\nRECORD\n\nDRAFT FLOW\n\nKB"}
    assert {s["direction"] for s in harness.seen} == {"outbound"}


def test_the_drafts_own_assembler_is_used():
    draft = definition(
        key="vetic_inbound", direction="inbound", customer_context="lookup",
        tools=["end_call", "lookup_customer"],
        prompt={"base_rules": "R", "call_flow": "F", "identified_caller_note": "Caller is {owner_name}."},
    )
    harness = fake_harness(case_ids=("only",))
    fake = FakeDashboard()
    runner.serve_run(dashboard_for(fake), claimed(agentKey="vetic_inbound", definition=draft), harness=harness, workers=1)
    assert harness.seen[0]["prompt"] == "R\n\nRECORD\n\nCaller is Kavita.\n\nF\n\nKB"
    assert harness.seen[0]["direction"] == "inbound"


def test_case_ids_and_case_limit_narrow_the_suite():
    harness = fake_harness(case_ids=("a", "b", "c", "d"))
    fake = FakeDashboard()
    runner.serve_run(dashboard_for(fake), claimed(caseIds=["d", "b", "zzz"]), harness=harness, workers=1)
    assert sorted(c["caseId"] for c in fake.sent("/cases")) == ["b", "d"]

    fake = FakeDashboard()
    runner.serve_run(dashboard_for(fake), claimed(caseLimit=1), harness=fake_harness(case_ids=("a", "b")), workers=1)
    assert [c["caseId"] for c in fake.sent("/cases")] == ["a"]


def test_a_case_that_blows_up_is_reported_as_an_error_and_the_run_continues():
    fake = FakeDashboard()
    outcome = runner.serve_run(dashboard_for(fake), claimed(), harness=fake_harness(raising=("case-b",)), workers=1)
    assert outcome == "completed"
    reported = {c["caseId"]: c for c in fake.sent("/cases")}
    assert reported["case-b"]["verdict"] == "ERROR"
    assert reported["case-b"]["reasoning"] == "model unavailable"
    assert reported["case-a"]["verdict"] == "PASS"


@pytest.mark.parametrize("run, message", [
    (claimed(agentKey="acme_sales"), "no test suite"),
    (claimed(agentKey=None), "no test suite"),
    (claimed(definition={"key": "vetic_outbound"}), "not a definition this runner can run"),
    (claimed(definition=definition(direction="inbound", customer_context="lookup",
                                   tools=["end_call", "lookup_customer"])), "outbound calls"),
    (claimed(caseIds=["does-not-exist"]), "None of the requested test cases"),
])
def test_a_run_it_cannot_play_is_failed_with_a_reason(run, message):
    fake = FakeDashboard()
    harness = fake_harness()
    assert runner.serve_run(dashboard_for(fake), run, harness=harness, workers=1) == "failed"
    finish = fake.sent("/finish")
    assert len(finish) == 1 and finish[0]["status"] == "failed"
    assert message in finish[0]["error"]
    assert fake.sent("/cases") == [] and harness.seen == []


def test_a_cancelled_run_stops_without_reporting_a_finish():
    fake = FakeDashboard(stop_after_cases=1)
    outcome = runner.serve_run(dashboard_for(fake), claimed(), harness=fake_harness(), workers=1)
    assert outcome == "stopped"
    assert fake.cases_seen == 1
    assert fake.sent("/finish") == []


def test_serve_once_plays_one_queued_run_and_stops():
    fake = FakeDashboard(queue=[claimed(id="run-1"), claimed(id="run-2")])
    served = runner.serve(dashboard_for(fake), once=True, workers=1, harness=fake_harness())
    assert served == 1
    assert [p for p, _, _ in fake.requests if p.endswith("/finish")] == ["run-1/finish"]


def test_serve_once_with_nothing_queued_returns_immediately():
    fake = FakeDashboard()
    assert runner.serve(dashboard_for(fake), once=True, harness=fake_harness()) == 0
    assert [p for p, _, _ in fake.requests] == ["claim"]


def test_serve_keeps_polling_until_work_arrives():
    fake = FakeDashboard()
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            fake.queue.append(claimed())
        if len(naps) > 5:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runner.serve(dashboard_for(fake), workers=1, poll_seconds=0.01, harness=fake_harness(), sleep=sleep)
    assert len(fake.sent("/finish")) == 1


@pytest.mark.parametrize("status, message", [(401, "rejected"), (403, "simulations:run")])
def test_a_refused_key_is_a_clear_error(status, message):
    fake = FakeDashboard(claim_status=status)
    with pytest.raises(runner.DashboardError, match=message):
        runner.serve(dashboard_for(fake), once=True, harness=fake_harness())


def test_every_builtin_agent_has_a_suite():
    import definition_loader

    suites = runner.load_agent_suites()
    assert set(runner.SUITES) | set(suites.SUITES) == set(definition_loader.BUILTIN_MODULES)
    assert not set(runner.SUITES) & set(suites.SUITES)


def sales_draft() -> dict:
    return definition(key="vetic_sales", direction="inbound", customer_context="lookup",
                      tools=["end_call", "lookup_customer", "search_knowledge_base"])


def fake_suites(case_ids=("s-1", "s-2", "s-3")):
    """Stands in for tests/eval/agent_suite.py."""
    played = []

    def run_case(case, definition):
        played.append((case["id"], definition.key, definition.prompt.base_rules))
        return {"case_id": case["id"], "direction": definition.direction, "case_type": "pricing",
                "verdict": "PASS", "violated_rules": [], "judge_reasoning": "[]",
                "transcript": "AARYA: Hello.", "turn_count": 2, "latency_ms": 5}

    return types.SimpleNamespace(
        SUITES={"vetic_sales": object()},
        load_cases=lambda agent_key: [{"id": i} for i in case_ids],
        run_case=run_case, played=played,
    )


def test_an_agent_with_its_own_suite_is_played_from_the_draft_without_the_harness():
    fake = FakeDashboard()
    harness = fake_harness()
    suites = fake_suites()
    run = claimed(agentKey="vetic_sales", definition=sales_draft())

    assert runner.serve_run(dashboard_for(fake), run, harness=harness, workers=1, suites_module=suites) == "completed"

    assert [c[0] for c in suites.played] == ["s-1", "s-2", "s-3"]
    # The draft itself is what was played, not the built-in definition.
    assert {c[1:] for c in suites.played} == {("vetic_sales", "DRAFT RULES")}
    assert harness.seen == []
    assert fake.sent("/progress") == [{"totalCases": 3}]
    assert {c["caseId"] for c in fake.sent("/cases")} == {"s-1", "s-2", "s-3"}
    assert fake.sent("/finish") == [{"status": "completed"}]


def test_case_ids_and_case_limit_narrow_an_agents_own_suite():
    fake = FakeDashboard()
    suites = fake_suites()
    runner.serve_run(dashboard_for(fake), claimed(agentKey="vetic_sales", definition=sales_draft(), caseIds=["s-3", "nope"]),
                     workers=1, suites_module=suites)
    runner.serve_run(dashboard_for(fake), claimed(agentKey="vetic_sales", definition=sales_draft(), caseLimit=1),
                     workers=1, suites_module=suites)
    assert [c[0] for c in suites.played] == ["s-3", "s-1"]


def test_credentials_are_fixed_when_the_runner_starts(monkeypatch):
    """Importing the eval harness reloads .env; a run must keep reporting to the
    dashboard and with the key it started with."""
    fake = FakeDashboard()
    dashboard = dashboard_for(fake)
    monkeypatch.setenv("MERIDIAN_API_KEY", "mrd_swapped_mid_run")
    monkeypatch.setenv("MERIDIAN_API_URL", "http://somewhere-else.test")
    runner.serve_run(dashboard, claimed(), harness=fake_harness(case_ids=("only",)), workers=1)
    assert {key for _, _, key in fake.requests} == {"mrd_test"}
    assert dashboard.base_url == "http://dashboard.test"
