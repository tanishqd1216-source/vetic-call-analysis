"""The calling console as a Vercel function.

Vercel finds this file by its name and serves the FastAPI `app` in it for
every path of the project.

The console (livekit_agent/webcall_server.py) is the same one that runs on a
PC. Here it runs apart from the voice agent, which is the daemon in
vercel.json: the two share no disk, so the console starts no agents, hands
every call to the shared worker, and has nothing to read the call's progress
from (the pages get that through the call instead, see room_feed.py).

It is never open to the public. Every request must carry the secret the
Meridian dashboard adds after checking the user's login. The console itself
checks that when WEBCALL_SHARED_SECRET is set; when it is not set, the check
below refuses everything, where a console on a PC would be left open.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "livekit_agent"))

os.environ.setdefault("AGENTS_MANAGED_EXTERNALLY", "true")
os.environ.setdefault("CONSOLE_AGENT_WORKER", "meridian_agent")
# The only writable place in a function, and it does not outlive the instance.
os.environ.setdefault("AGENT_ENV_FILE", "/tmp/agent.env")
os.environ.setdefault("RECORDINGS_DIR", "/tmp/recordings")
os.environ.setdefault("DASHBOARD_STATE_PATH", "/tmp/dashboard_state.json")
os.environ.setdefault("OUTBOUND_DASHBOARD_STATE_PATH", "/tmp/dashboard_state_outbound.json")
os.environ.setdefault("LATENCY_CSV_PATH", "/tmp/latency_logs_outbound.csv")
os.environ.setdefault("INBOUND_LATENCY_CSV_PATH", "/tmp/latency_logs_inbound.csv")

from fastapi import Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from webcall_server import app  # noqa: E402


@app.middleware("http")
async def refuse_without_a_secret(request: Request, call_next):
    if not os.environ.get("WEBCALL_SHARED_SECRET") and request.url.path != "/healthz":
        return JSONResponse(
            {"error": "the console is not configured: WEBCALL_SHARED_SECRET is not set"}, status_code=503,
        )
    return await call_next(request)
