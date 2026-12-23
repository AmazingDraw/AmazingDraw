#!/bin/bash
set -euo pipefail

_START_SCRIPTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG_FILE="${CU_CONFIG_FILE:-$(python3 "${_START_SCRIPTS_DIR}/amazingdraw_paths.py" get config_file 2>/dev/null || echo "${_START_SCRIPTS_DIR}/config.json")}"

# 默认值
COMFYUI_DIR="$HOME/ComfyUI"
COMFY_URL="http://127.0.0.1:8188"
COMFY_HOST="127.0.0.1"
COMFY_PORT="8188"
COMFY_IS_LOCAL="1"
OUTPUT_DIR="$HOME/Downloads/draw_things"
WORKSPACE="$HOME/.amazingdraw"

# 如果存在 config.json，用 python 轻量提取
if [ -f "$CONFIG_FILE" ]; then
  COMFYUI_DIR=$(python3 -c "import json, os, sys; print(os.path.expanduser(json.load(open(sys.argv[1], encoding='utf-8')).get('comfyui_dir', os.path.expanduser('~/ComfyUI'))))" "$CONFIG_FILE")
  eval "$(python3 -c "
import json, shlex, sys, urllib.parse
raw = str(json.load(open(sys.argv[1], encoding='utf-8')).get('comfyui_host') or 'http://127.0.0.1:8188').strip()
if '://' not in raw:
    raw = 'http://' + raw
p = urllib.parse.urlparse(raw)
scheme = p.scheme or 'http'
host = p.hostname or '127.0.0.1'
port = p.port or (443 if scheme == 'https' else 8188)
netloc = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
url = f'{scheme}://{netloc}'
is_local = '1' if host.lower() in ('127.0.0.1', 'localhost', '::1', '0.0.0.0') else '0'
print(f'COMFY_URL={shlex.quote(url)}')
print(f'COMFY_HOST={shlex.quote(host)}')
print(f'COMFY_PORT={shlex.quote(str(port))}')
print(f'COMFY_IS_LOCAL={shlex.quote(is_local)}')
" "$CONFIG_FILE")"
  OUTPUT_DIR=$(python3 -c "import json, os, sys; print(os.path.expanduser(json.load(open(sys.argv[1], encoding='utf-8')).get('output_dir', '~/Downloads/draw_things')))" "$CONFIG_FILE")
  WORKSPACE=$(python3 "$(cd "$(dirname "$0")/.." && pwd)/amazingdraw_paths.py" get workspace)
fi

COMFYUI_MAIN="$COMFYUI_DIR/main.py"
if [ -f "$COMFYUI_DIR/.venv/Scripts/python.exe" ]; then
  COMFYUI_VENV="$COMFYUI_DIR/.venv/Scripts/python.exe"
elif [ -f "$COMFYUI_DIR/.venv/bin/python" ]; then
  COMFYUI_VENV="$COMFYUI_DIR/.venv/bin/python"
else
  COMFYUI_VENV="$(command -v python3 || command -v python || echo "$COMFYUI_DIR/.venv/bin/python")"
fi
COMFY_PID_FILE="/tmp/comfyui-headless.pid"
COMFY_LOG="/tmp/comfyui-headless.log"
DETACHED_SPAWN="$(cd "$(dirname "$0")" && pwd)/detached_spawn.py"

start_comfyui() {
  if curl -fsS "${COMFY_URL}/system_stats" >/dev/null 2>&1; then
    echo "✅ ComfyUI 已运行: ${COMFY_URL}"
    return 0
  fi

  if [ "$COMFY_IS_LOCAL" != "1" ]; then
    echo "❌ 远程 ComfyUI 不可达: ${COMFY_URL}（非本机地址，跳过本地启动）" >&2
    return 1
  fi

  local LISTEN_HOST="$COMFY_HOST"
  if [ "$LISTEN_HOST" = "localhost" ]; then
    LISTEN_HOST="127.0.0.1"
  fi

  echo "🚀 启动 ComfyUI 后端..."
  cd "$COMFYUI_DIR"
  python3 "$DETACHED_SPAWN" \
    --cwd "$COMFYUI_DIR" \
    --log "$COMFY_LOG" \
    --pid-file "$COMFY_PID_FILE" \
    -- "$COMFYUI_VENV" "$COMFYUI_MAIN" \
    --user-directory "$COMFYUI_DIR/user" \
    --input-directory "$COMFYUI_DIR/input" \
    --output-directory "$OUTPUT_DIR" \
    --base-directory "$COMFYUI_DIR" \
    --database-url "sqlite:///$COMFYUI_DIR/user/comfyui.db" \
    --log-stdout --listen "$LISTEN_HOST" --port "$COMFY_PORT" --enable-manager >/dev/null

  for _ in $(seq 1 120); do
    if curl -fsS "${COMFY_URL}/system_stats" >/dev/null 2>&1; then
      echo "✅ ComfyUI 已启动: ${COMFY_URL}"
      return 0
    fi
    sleep 1
  done

  echo "❌ ComfyUI 启动超时，请检查日志: $COMFY_LOG"
  stop_all
  return 1
}

stop_all() {
  if [ "$COMFY_IS_LOCAL" != "1" ]; then
    echo "ℹ️ 远程 ComfyUI (${COMFY_URL}) 无法从本机停止"
    return 0
  fi
  COMFY_PIDS=$( {
      if [ -f "$COMFY_PID_FILE" ]; then
        cat "$COMFY_PID_FILE" 2>/dev/null || true
        printf '\n'
      fi
      if command -v pgrep >/dev/null 2>&1; then
        pgrep -f '/Applications/ComfyUI.app/Contents/Resources/ComfyUI/main.py' || true
        pgrep -f 'ComfyUI/main.py' || true
        pgrep -f 'multiprocessing.resource_tracker' || true
      fi
    } | awk 'NF' | sort -u | tr '\n' ' ' )

  if [ -z "${COMFY_PIDS// /}" ]; then
    rm -f "$COMFY_PID_FILE"
    echo "ℹ️ ComfyUI 未运行"
    return 0
  fi

  echo "✋ 停止 ComfyUI: $COMFY_PIDS"
  # shellcheck disable=SC2086
  kill $COMFY_PIDS 2>/dev/null || true

  for _ in $(seq 1 15); do
    if ! curl -fsS "${COMFY_URL}/system_stats" >/dev/null 2>&1; then
      STILL_RUNNING=0
      for pid in $COMFY_PIDS; do
        if kill -0 "$pid" 2>/dev/null; then
          STILL_RUNNING=1
          break
        fi
      done
      if [ "$STILL_RUNNING" -eq 0 ]; then
        rm -f "$COMFY_PID_FILE"
        echo "✅ 已停止 ComfyUI"
        return 0
      fi
    fi
    sleep 1
  done

  echo "⚠️ ComfyUI 未在 15s 内退出，执行强制停止"
  # shellcheck disable=SC2086
  kill -9 $COMFY_PIDS 2>/dev/null || true
  rm -f "$COMFY_PID_FILE"
  echo "✅ 已强制停止 ComfyUI"
}

status_all() {
  if curl -fsS "${COMFY_URL}/system_stats" >/dev/null 2>&1; then
    echo "✅ ComfyUI: ${COMFY_URL}"
  else
    echo "ℹ️ ComfyUI 未运行 (${COMFY_URL})"
  fi
}

case "${1:-start}" in
  -h|--help|help)
    echo "用法: $0 [start|stop|status]"
    echo ""
    echo "选项/指令:"
    echo "  start   启动 ComfyUI 后端并挂载 draw_things 磁盘目录"
    echo "  stop    安全停止所有 ComfyUI 主进程与子进程"
    echo "  status  查看当前服务运行状态"
    exit 0
    ;;
  start)
    start_comfyui
    ;;
  stop)
    stop_all
    ;;
  status)
    status_all
    ;;
  *)
    echo "用法: $0 [start|stop|status|help]"
    exit 1
    ;;
esac
