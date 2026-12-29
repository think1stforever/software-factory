#!/bin/bash
set -euo pipefail

HOST="${GLIDE_HOST:-127.0.0.1}"
PORT="${GLIDE_PORT:-11435}"
HARNESS_HOME="${SF_HARNESS_HOME:-${HOME}/.software-factory}"
MODEL="${GLIDE_MODEL:-${HARNESS_HOME}/models/fastino_GLiDE-9B-Q5_K_S.gguf}"
BIN="${GLIDE_SERVER_BIN:-$(command -v llama-server 2>/dev/null || printf '%s/.local/bin/llama-server' "$HOME")}"
LOG_FILE="${GLIDE_LOG_FILE:-/tmp/llama-glide-9b.log}"
ACTION="${1:-exec}"

case "$HOST" in
  127.0.0.1|localhost|::1) ;;
  *)
    printf 'loopback host required
' >&2
    exit 2
    ;;
esac

case "$ACTION" in
  status|health)
    curl -fsS "http://${HOST}:${PORT}/health"
    printf '
'
    exit 0
    ;;
  stop)
    pids="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
    if [ -n "$pids" ]; then
      kill $pids 2>/dev/null || true
    fi
    exit 0
    ;;
  start)
    if curl -fsS "http://${HOST}:${PORT}/health" >/dev/null 2>&1; then
      printf '{"status":"already_running","host":"%s","port":%s}
' "$HOST" "$PORT"
      exit 0
    fi
    export GGML_METAL_SHARED_BUFFERS_ENABLE=1
    nohup "$BIN" -m "$MODEL" --host "$HOST" --port "$PORT" -ngl 99 -fa on -c 4096 -np 4 -kvu --cache-ram 0 --no-webui --no-reasoning-preserve >"$LOG_FILE" 2>&1 </dev/null &
    for _ in $(seq 1 60); do
      if curl -fsS "http://${HOST}:${PORT}/health" >/dev/null 2>&1; then
        printf '{"status":"started","host":"%s","port":%s}
' "$HOST" "$PORT"
        exit 0
      fi
      sleep 0.25
    done
    printf '{"status":"timeout","log":"%s"}
' "$LOG_FILE" >&2
    exit 1
    ;;
  exec)
    export GGML_METAL_SHARED_BUFFERS_ENABLE=1
    exec "$BIN" -m "$MODEL" --host "$HOST" --port "$PORT" -ngl 99 -fa on -c 4096 -np 4 -kvu --cache-ram 0 --no-webui --no-reasoning-preserve
    ;;
  *)
    printf 'usage: %s [exec|start|stop|status]
' "$0" >&2
    exit 2
    ;;
esac
