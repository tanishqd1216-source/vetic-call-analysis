"""One worker for any agent.

agent_outbound.py and agent_inbound.py each run a single, fixed agent. This
worker runs whichever agent the call asks for: the dispatcher names it in the
job metadata, and the definition is loaded at the start of the call from the
Meridian dashboard (or from this repository, for the built-in ones).

    python agent_worker.py dev
    python agent_worker.py start

Dispatch it by its agent name with the agent key in the metadata:

    RoomAgentDispatch(agent_name="meridian_agent", metadata='{"agent": "vetic_outbound"}')

An outbound job may also name who it is calling: {"agent": "...", "customer": "<id or phone>"}.
A worker pinned to one agent can set AGENT_KEY instead of using metadata.

The web console (webcall_server.py) still dispatches the two fixed workers; it
has not been switched to this one.
"""
import logging

import chromadb  # noqa: F401  imported while the job process prewarms, not during a call
from dotenv import load_dotenv
from livekit.agents import JobContext, WorkerOptions, cli
from livekit.plugins import openai, sarvam, silero  # noqa: F401  plugins must register at import
try:  # Optional: only LLM_PROVIDER=gemini uses it, but it has to register here like the others.
    from livekit.plugins import google  # noqa: F401
except ImportError:
    pass

try:
    from livekit.plugins import noise_cancellation  # noqa: F401
except Exception as e:
    # On some Windows dev machines the plugin's native DLL is blocked by an
    # Application Control policy (WinError 4551) at import time. Degrade to no
    # noise cancellation locally rather than crashing the whole agent process.
    noise_cancellation = None
    logging.getLogger(__name__).warning(f"noise_cancellation plugin unavailable, running without BVC: {e}")

import vetic_live_db  # noqa: F401  loads the customer data source once per process
import agent_runtime
from agent_shared import setup_langsmith

load_dotenv(override=True)
load_dotenv("../.env", override=True)
logger = logging.getLogger("meridian-agent")
logger.setLevel(logging.INFO)

AGENT_NAME = "meridian_agent"


async def entrypoint(ctx: JobContext) -> None:
    await agent_runtime.run_agent(ctx)


if __name__ == "__main__":
    setup_langsmith(logger)
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, agent_name=AGENT_NAME))
