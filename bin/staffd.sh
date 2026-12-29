#!/bin/zsh
# bin/staffd.sh - ssh tunnel to node-b llm-stack + staffd
set -e
# launchd starts with a minimal PATH: make Homebrew and user bins resolvable so
# MCP servers (uvx/npx from mcp.yaml) can start.
export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
TUNNEL_PID=""

cleanup() {
  if [ -n "$TUNNEL_PID" ] && kill -0 "$TUNNEL_PID" 2>/dev/null; then
    kill "$TUNNEL_PID" 2>/dev/null || true
    wait "$TUNNEL_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

if ! nc -z 127.0.0.1 8765 2>/dev/null; then
  ssh -N -L 8765:127.0.0.1:8765 node-b &
  TUNNEL_PID=$!
  tunnel_up=0
  for _ in {1..20}; do
    if nc -z 127.0.0.1 8765 2>/dev/null; then
      tunnel_up=1
      break
    fi
    if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then
      break
    fi
    sleep 0.5
  done
  if [ "$tunnel_up" -ne 1 ]; then
    echo "staffd: WARNING - ssh tunnel to node-b:8765 failed to come up; starting without local inference (free cloud fallbacks still work)" >&2
    TUNNEL_PID=""
  fi
fi

SECRETS_ENV="$HOME/.xnch/config/env/secrets.env"
if [ -f "$SECRETS_ENV" ]; then
  set -a
  source "$SECRETS_ENV" || true
  set +a
fi

cd "$HOME/xnchSystems/staffd"
"$HOME/xnchSystems/staffd/.venv/bin/uvicorn" staffd.api:create_app --factory \
  --host 127.0.0.1 --port 4700 &
UVICORN_PID=$!
wait "$UVICORN_PID"
