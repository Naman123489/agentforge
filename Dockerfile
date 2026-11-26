# AgentForge API for Google Cloud Run (docs/DEPLOY_FREE.md). Builds run inside this container with the local runner:
# Python checks use this interpreter, frontends use Node 22, visual QA uses Playwright's headless Chromium.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY deploy/cloudrun/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* /root/.cache/pip

COPY pyproject.toml ./
COPY config ./config
COPY contracts ./contracts
COPY engine ./engine
COPY server ./server
COPY examples ./examples

# Commits made by the pipeline's checkpoints need an identity.
RUN git config --global user.name "AgentForge" && git config --global user.email "agentforge@localhost" \
    && git config --global init.defaultBranch main

ENV AF_SANDBOX=local \
    AF_ROUTER_CONFIG=config/profiles/web-nemotron.toml \
    AF_REQUIRE_USER_KEY=1 \
    PYTHONUNBUFFERED=1
# Cloud Run sets PORT (8080).
CMD ["sh", "-c", "exec uvicorn server.app:app --host 0.0.0.0 --port ${PORT:-8080} --timeout-keep-alive 75"]
