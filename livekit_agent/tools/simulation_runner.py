"""Runs the test calls that Agent Studio queues.

When someone presses "Run test calls" on a draft in Agent Studio, the dashboard
queues a run. This process asks the dashboard for queued runs, plays the
agent's golden-set calls (tests/eval/) against the draft with the same eval
harness used for release checks, and reports each case back as it finishes.

    python tools/simulation_runner.py            # keep serving runs until stopped
    python tools/simulation_runner.py --once     # serve at most one run, then exit

Needs MERIDIAN_API_KEY with the simulations:run scope (new keys have it),
MERIDIAN_API_URL unless the dashboard backend is on localhost:4000, and
OPENAI_API_KEY: every test call is a real conversation with the model plus a
judge call, so each run spends real credit.

What a run does and does not test:
- It tests the draft's prompt: its rules and call flow, assembled the way the
  draft says. Customer records come from the synthetic eval fixture.
- It is a text simulation. Voice, the spoken greeting and goodbye lines and
  turn-taking are not exercised.
- For the two support agents the simulated agent uses the harness's own tool
  set and guards, not the draft's tool list. Every other agent is played by
  tests/eval/agent_suite.py with the draft's own prompt and tools and nothing
  added, which is closer to a real call.
- Several cases flip between pass and fail from run to run, so compare a draft
  against a run of the live version rather than reading one score in isolation.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import logging
import os
import sys
import time
from typing import Any

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_DIR = os.path.dirname(HERE)
sys.path.insert(0, AGENT_DIR)

import meridian_config  # noqa: E402
from agent_definition import AgentDefinition, DefinitionError  # noqa: E402

logger = logging.getLogger("simulation_runner")

POLL_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 20.0
DEFAULT_WORKERS = 4

# Which golden set tests which agent. The two support agents are tested by the
# eval harness (tests/eval/run_eval.py), by call direction. Every other agent
# has its suite in tests/eval/agent_suite.py, which plays a conversation the
# way a call runs, with nothing injected. An agent in neither has no test
# suite yet; its runs are failed with a message saying so.
SUITES = {
    "vetic_outbound": "outbound",
    "vetic_inbound": "inbound",
}


class RunStopped(Exception):
    """The dashboard no longer wants results for this run (it was cancelled)."""


class DashboardError(Exception):
    """The dashboard refused a request in a way retrying will not fix."""


class Dashboard:
    def __init__(self, client: httpx.Client):
        self._client = client
        # Read once. The eval harness reloads .env when it is imported, and a
        # run must not change which dashboard or key it reports to part-way.
        self.base_url = meridian_config.base_url()
        self._headers = meridian_config.auth_headers()

    def _post(self, path: str, body: dict | None = None) -> httpx.Response:
        url = f"{self.base_url}/api/agent/simulations/{path}"
        response = self._client.post(url, json=body or {}, headers=self._headers)
        if response.status_code == 401:
            raise DashboardError("the dashboard rejected MERIDIAN_API_KEY")
        if response.status_code == 403:
            raise DashboardError("MERIDIAN_API_KEY lacks the simulations:run scope")
        return response

    def claim(self) -> dict[str, Any] | None:
        response = self._post("claim")
        if response.status_code == 204:
            return None
        response.raise_for_status()
        return response.json()

    def _report(self, run_id: str, what: str, body: dict) -> None:
        response = self._post(f"{run_id}/{what}", body)
        if response.status_code in (404, 409):
            raise RunStopped(f"the dashboard stopped accepting results for run {run_id}")
        response.raise_for_status()

    def progress(self, run_id: str, total_cases: int) -> None:
        self._report(run_id, "progress", {"totalCases": total_cases})

    def case(self, run_id: str, result: dict) -> None:
        self._report(run_id, "cases", result)

    def finish(self, run_id: str, status: str, error: str | None = None) -> None:
        body: dict[str, Any] = {"status": status}
        if error:
            body["error"] = error[:2000]
        self._report(run_id, "finish", body)


def load_harness():
    """The eval harness (tests/eval/run_eval.py). Imported on first use: it
    loads the agents and points the customer database at the eval fixture."""
    eval_dir = os.path.join(AGENT_DIR, "tests", "eval")
    if eval_dir not in sys.path:
        sys.path.insert(0, eval_dir)
    import run_eval

    return run_eval


def load_agent_suites():
    """tests/eval/agent_suite.py, imported on first use."""
    eval_dir = os.path.join(AGENT_DIR, "tests", "eval")
    if eval_dir not in sys.path:
        sys.path.insert(0, eval_dir)
    import agent_suite

    return agent_suite


def use_draft_prompt(harness, definition: AgentDefinition) -> None:
    """Make the harness build each case's system prompt from the draft, with the
    draft's own assembler, instead of from the prompts in this repository."""

    def build_system_prompt(direction, base_rules, call_flow, user_context="", owner_name=""):
        return definition.build_instructions(user_context, owner_name) + harness.KB_SUFFIX

    harness.build_system_prompt = build_system_prompt


def select_cases(harness, direction: str, case_ids: list[str], case_limit: int | None) -> list[dict]:
    cases = harness.load_golden_set(direction)
    if case_ids:
        wanted = set(case_ids)
        cases = [c for c in cases if c["id"] in wanted]
    if case_limit:
        cases = cases[:case_limit]
    return cases


def case_report(result: dict) -> dict:
    """One harness result in the shape the dashboard stores."""
    return {
        "caseId": result["case_id"],
        "caseType": result.get("case_type"),
        "verdict": result["verdict"] if result["verdict"] in ("PASS", "FAIL", "ERROR") else "ERROR",
        "violatedRules": [str(r) for r in result.get("violated_rules") or []],
        "reasoning": (result.get("judge_reasoning") or "")[:20000],
        "transcript": result.get("transcript") or "",
        "turnCount": int(result.get("turn_count") or 0),
        "latencyMs": int(result.get("latency_ms") or 0),
    }


def _run_case(harness, case: dict, direction: str, definition: AgentDefinition, suites=None) -> dict:
    """One case. With `suites` the case belongs to an agent_suite.py suite and
    is played against the draft definition as a whole; otherwise it is a
    support-agent case and goes through the eval harness."""
    try:
        if suites is not None:
            return suites.run_case(case, definition)
        return harness.run_case(case, direction, definition.prompt.base_rules, definition.prompt.call_flow)
    except Exception as e:  # one broken case must not sink the run
        return {
            "case_id": case["id"], "direction": direction, "case_type": case.get("type"),
            "verdict": "ERROR", "violated_rules": [], "judge_reasoning": str(e),
            "transcript": "", "turn_count": 0, "latency_ms": 0,
        }


def serve_run(dashboard: Dashboard, run: dict, harness=None, workers: int = DEFAULT_WORKERS,
              suites_module=None) -> str:
    """Plays one claimed run to the end. Returns how it ended:
    "completed", "failed" (reported to the dashboard) or "stopped" (cancelled)."""
    run_id = run["id"]
    agent_key = run.get("agentKey")

    def fail(message: str) -> str:
        logger.warning("run %s failed: %s", run_id, message)
        try:
            dashboard.finish(run_id, "failed", message)
        except RunStopped:
            return "stopped"
        return "failed"

    direction = SUITES.get(agent_key or "")
    suites = None
    if direction is None:
        try:
            suites = suites_module or load_agent_suites()
        except Exception as e:
            return fail(f"The test suites could not be loaded: {e}")
        if (agent_key or "") not in suites.SUITES:
            return fail(f"There is no test suite for the agent '{agent_key}' yet.")
    try:
        definition = AgentDefinition.from_dict(run["definition"])
    except DefinitionError as e:
        return fail(f"The draft is not a definition this runner can run: {e}")
    if suites is not None:
        direction = definition.direction
    elif definition.direction != direction:
        return fail(
            f"The draft is an {definition.direction} agent, but the test suite for "
            f"'{agent_key}' is for {direction} calls."
        )

    try:
        if suites is not None:
            cases = suites.load_cases(agent_key)
            wanted = set(run.get("caseIds") or [])
            if wanted:
                cases = [c for c in cases if c["id"] in wanted]
            if run.get("caseLimit"):
                cases = cases[: run["caseLimit"]]
        else:
            harness = harness or load_harness()
            cases = select_cases(harness, direction, run.get("caseIds") or [], run.get("caseLimit"))
    except Exception as e:
        return fail(f"The test suite could not be loaded: {e}")
    if not cases:
        return fail("None of the requested test cases exist in this agent's suite.")

    if suites is None:
        use_draft_prompt(harness, definition)
    logger.info("run %s: %d %s cases for %s", run_id, len(cases), direction, agent_key)
    try:
        dashboard.progress(run_id, len(cases))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            pending = [pool.submit(_run_case, harness, case, direction, definition, suites) for case in cases]
            try:
                for future in concurrent.futures.as_completed(pending):
                    result = future.result()
                    logger.info("run %s: %s -> %s", run_id, result["case_id"], result["verdict"])
                    dashboard.case(run_id, case_report(result))
            except RunStopped:
                for future in pending:
                    future.cancel()
                raise
        dashboard.finish(run_id, "completed")
    except RunStopped as e:
        logger.info("%s", e)
        return "stopped"
    return "completed"


def serve(dashboard: Dashboard, *, once: bool = False, workers: int = DEFAULT_WORKERS,
          poll_seconds: float = POLL_SECONDS, harness=None, sleep=time.sleep) -> int:
    """Claims and plays runs. Returns the number of runs it played."""
    served = 0
    announced_waiting = False
    while True:
        try:
            run = dashboard.claim()
        except httpx.HTTPError as e:
            logger.warning("could not reach the dashboard: %s", e)
            run = None
        if run is None:
            if once:
                return served
            if not announced_waiting:
                logger.info("waiting for test runs from %s", dashboard.base_url)
                announced_waiting = True
            sleep(poll_seconds)
            continue

        announced_waiting = False
        try:
            outcome = serve_run(dashboard, run, harness=harness, workers=workers)
        except httpx.HTTPError as e:
            # The dashboard marks the run failed itself once it has gone stale.
            logger.error("lost the dashboard during run %s: %s", run.get("id"), e)
            outcome = "lost"
        logger.info("run %s %s", run.get("id"), outcome)
        served += 1
        if once:
            return served


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="serve at most one run, then exit")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="test calls to run at the same time")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    # One line per request (the polling, and every model call of every test
    # conversation) would bury the run's own progress.
    for noisy in ("httpx", "httpx2", "httpcore", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    from dotenv import load_dotenv

    load_dotenv(os.path.join(AGENT_DIR, ".env"))
    if not meridian_config.api_key():
        print("MERIDIAN_API_KEY is not set", file=sys.stderr)
        return 2
    import llm_provider

    if not llm_provider.api_key():
        print(f"{llm_provider.api_key_name()} is not set; test calls need it", file=sys.stderr)
        return 2

    with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        try:
            serve(Dashboard(client), once=args.once, workers=args.workers)
        except DashboardError as e:
            print(str(e), file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
