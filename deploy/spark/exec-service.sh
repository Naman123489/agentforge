#!/usr/bin/env bash
# Run the AgentForge execution service on the Spark as a systemd user unit (loopback only).
#   ./exec-service.sh install   # create venv deps + unit, start it
#   ./exec-service.sh status | logs | stop
# Reach it from the AgentForge machine with:  ssh -N -L 8765:127.0.0.1:8765 <user>@<spark>
# Copy ~/.agentforge-exec/token to that machine (scp); never paste it anywhere.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
WORKSPACE="${AGENTFORGE_LOCAL_WORKSPACE:-$HOME/agentforge-ws}"
PORT="${AGENTFORGE_EXEC_PORT:-8765}"
UNIT="$HOME/.config/systemd/user/agentforge-exec.service"

case "${1:-install}" in
  install)
    [ -x "$ROOT/.venv/bin/python" ] || python3 -m venv "$ROOT/.venv"
    "$ROOT/.venv/bin/pip" install -q -e "$ROOT[exec]"
    mkdir -p "$WORKSPACE" "$(dirname "$UNIT")"
    cat > "$UNIT" <<EOF
[Unit]
Description=AgentForge execution service (loopback only)
After=network.target

[Service]
WorkingDirectory=$ROOT
Environment=AGENTFORGE_LOCAL_WORKSPACE=$WORKSPACE
Environment=AGENTFORGE_EXEC_PORT=$PORT
ExecStart=$ROOT/.venv/bin/python -m exec_service --host 127.0.0.1 --port $PORT
Restart=on-failure
NoNewPrivileges=true

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now agentforge-exec.service
    sleep 2
    curl -fsS "http://127.0.0.1:$PORT/v1/health" && echo
    echo "token file: $HOME/.agentforge-exec/token (copy it with scp; do not print it)"
    ;;
  status) systemctl --user status agentforge-exec.service --no-pager ;;
  logs)   journalctl --user -u agentforge-exec.service -n 100 --no-pager ;;
  stop)   systemctl --user disable --now agentforge-exec.service ;;
  *) echo "usage: $0 install|status|logs|stop" >&2; exit 2 ;;
esac
