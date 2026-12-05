# One image for all three processes in this directory. The compose file (in the
# ai-call-agent-master repo) runs it three times with different commands:
#
#   python webcall_server.py          the calling console (default)
#   python agent_inbound.py start     inbound worker
#   python agent_outbound.py start    outbound worker
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libgomp1: needed by onnxruntime (Chroma's embedding model, Silero VAD).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only PyTorch first. requirements.txt pulls in sentence-transformers, and
# without this pip installs the multi-gigabyte CUDA build.
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --create-home --uid 10001 agent \
    && mkdir -p /data \
    && chown agent:agent /data /app
USER agent

COPY --chown=agent:agent . .

# Model files the workers need at call time (Silero VAD and friends), fetched
# now so the first call does not wait on a download.
RUN python agent_inbound.py download-files

# Shared between the three containers through a volume mounted at /data: the
# settings file the console edits and the agents re-read, each agent's live
# call state, the latency logs and call recordings.
ENV AGENT_ENV_FILE=/data/agent.env \
    DASHBOARD_STATE_PATH=/data/dashboard_state.json \
    OUTBOUND_DASHBOARD_STATE_PATH=/data/dashboard_state_outbound.json \
    LATENCY_CSV_PATH=/data/logs/latency_logs_outbound.csv \
    INBOUND_LATENCY_CSV_PATH=/data/logs/latency_logs_inbound.csv \
    RECORDINGS_DIR=/data/recordings \
    WEBCALL_HOST=0.0.0.0 \
    WEBCALL_PORT=8080 \
    AGENTS_MANAGED_EXTERNALLY=true

EXPOSE 8080
VOLUME ["/data"]

CMD ["python", "webcall_server.py"]
