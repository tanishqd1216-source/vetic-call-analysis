"""The calling console as a Vercel function.

The console (livekit_agent/webcall_server.py) is the same one that runs on a
PC. Here it runs apart from the voice agent, which is the daemon in
vercel.json: the two share no disk, so the console starts no agents, hands
every call to the shared worker, and has nothing to read the call's progress
from (the pages get that through the call instead, see room_feed.py).

It is never open to the public. Every request must carry the secret the
Meridian dashboard adds after checking the user's login, and without a secret
configured this refuses everything.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "livekit_agent"))

os.environ.setdefault("AGENTS_MANAGED_EXTERNALLY", "true")
os.environ.setdefault("CONSOLE_AGENT_WORKER", "meridian_agent")
# The only writable place in a function, and it does not outlive the request's instance.
os.environ.setdefault("AGENT_ENV_FILE", "/tmp/agent.env")
os.environ.setdefault("RECORDINGS_DIR", "/tmp/recordings")
os.environ.setdefault("DASHBOARD_STATE_PATH", "/tmp/dashboard_state.json")
os.environ.setdefault("OUTBOUND_DASHBOARD_STATE_PATH", "/tmp/dashboard_state_outbound.json")
os.environ.setdefault("LATENCY_CSV_PATH", "/tmp/latency_logs_outbound.csv")
os.environ.setdefault("INBOUND_LATENCY_CSV_PATH", "/tmp/latency_logs_inbound.csv")

if os.environ.get("WEBCALL_SHARED_SECRET"):
    from webcall_server import app  # noqa: E402,F401
else:
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def refuse(path: str):
        return JSONResponse({"error": "the console is not configured: WEBCALL_SHARED_SECRET is not set"}, status_code=503)
