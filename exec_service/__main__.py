"""python -m exec_service [--host 127.0.0.1] [--port 8765]

Binds to loopback by default; reach it from the AgentForge machine through an SSH tunnel:
    ssh -N -L 8765:127.0.0.1:8765 <user>@<spark>
A LAN address needs AGENTFORGE_EXEC_ALLOW_LAN=1, and 0.0.0.0 / :: are refused (never expose this service).
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys


def main(argv: list[str] | None = None) -> None:
    from .support import ExecConfig

    cfg = ExecConfig.from_env()
    ap = argparse.ArgumentParser(prog="exec_service")
    ap.add_argument("--host", default=cfg.host)
    ap.add_argument("--port", type=int, default=cfg.port)
    args = ap.parse_args(argv)
    host = args.host
    if host in ("0.0.0.0", "::", ""):
        sys.exit("refusing to bind all interfaces: the execution service must not be reachable from the internet")
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        sys.exit(f"--host must be an IP address or localhost, got {host!r}")
    if not loopback:
        if os.environ.get("AGENTFORGE_EXEC_ALLOW_LAN") != "1":
            sys.exit("binding a non-loopback address needs AGENTFORGE_EXEC_ALLOW_LAN=1 (prefer an SSH tunnel)")
        if not ipaddress.ip_address(host).is_private:
            sys.exit("refusing to bind a public address")
    cfg.host, cfg.port = host, args.port

    import uvicorn

    from .app import create_app
    app = create_app(cfg)
    print(f"AgentForge execution service on http://{host}:{args.port}  workspace root: {cfg.workspace_root}\n"
          f"token file: {cfg.state_dir / 'token'} (copy it to the AgentForge machine; never paste it in chat)",
          flush=True)
    uvicorn.run(app, host=host, port=args.port, log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
