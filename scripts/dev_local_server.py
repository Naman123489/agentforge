"""Run the AgentForge API with local mode enabled (development helper).

    python scripts/dev_local_server.py --port 8010 --exec-url http://127.0.0.1:8765 --exec-token-file ~/.agentforge-exec/token
    python scripts/dev_local_server.py ... --no-auth      # local development only: disables the platform token

Cloud mode keeps working in the same process (same Nebius settings from .env).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--exec-url", default=os.environ.get("AGENTFORGE_EXEC_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--exec-token-file", default=os.environ.get("AGENTFORGE_EXEC_TOKEN_FILE"))
    ap.add_argument("--no-auth", action="store_true", help="development only: no bearer token on /api/v1")
    a = ap.parse_args()
    os.environ["AF_LOCAL_MODE"] = "1"
    os.environ["AF_SERVER_PORT"] = str(a.port)
    os.environ["AGENTFORGE_EXEC_URL"] = a.exec_url
    if a.exec_token_file:
        os.environ["AGENTFORGE_EXEC_TOKEN_FILE"] = str(Path(a.exec_token_file).expanduser())
    if a.no_auth:
        os.environ["AF_AUTH"] = "off"
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    import uvicorn
    uvicorn.run("server.app:app", host="127.0.0.1", port=a.port, log_level="info")


if __name__ == "__main__":
    main()
