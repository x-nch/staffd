#!/bin/zsh
# bin/staffd.sh - ssh tunnel to node-b llm-stack + staffd
set -e
TUNNEL_PID=""
if ! nc -z 127.0.0.1 8765 2>/dev/null; then
  ssh -N -L 8765:127.0.0.1:8765 node-b &
  TUNNEL_PID=$!
  sleep 2
fi
trap '[ -n "$TUNNEL_PID" ] && kill $TUNNEL_PID' EXIT
cd "$HOME/xnchSystems/staffd"
exec "$HOME/xnchSystems/staffd/.venv/bin/uvicorn" staffd.api:create_app --factory --host 127.0.0.1 --port 4700
