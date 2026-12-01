#!/usr/bin/env bash
# ============================================================
#  Task Hub - start the service (Linux)
#  ASCII only, LF line endings.
#
#  Loads .env (SESSION_SECRET / PORT) then starts uvicorn.
#  Mirrors run.bat. No hardcoded paths - locates project via $0.
# ============================================================
set -u
cd "$(dirname "$0")/../.." || exit 1  # deploy/linux -> project root
PROJECT="$(pwd)"

# ---- locate a python that actually has uvicorn ---------------
find_py() {
  if [ -x "$PROJECT/.venv/bin/python" ]; then
    "$PROJECT/.venv/bin/python" -c "import uvicorn" >/dev/null 2>&1 && { echo "$PROJECT/.venv/bin/python"; return; }
  fi
  if command -v python3 >/dev/null 2>&1; then
    python3 -c "import uvicorn" >/dev/null 2>&1 && { command -v python3; return; }
  fi
  if command -v python >/dev/null 2>&1; then
    python -c "import uvicorn" >/dev/null 2>&1 && { command -v python; return; }
  fi
}
PY="$(find_py)"
if [ -z "$PY" ]; then
  echo "============================================================"
  echo "  [ERROR] No usable Python environment found."
  echo "============================================================"
  echo "  Checked: .venv/bin/python, python3, python (need uvicorn)"
  echo "  FIX: run ./deploy/linux/setup.sh first (creates .venv and"
  echo "       installs dependencies), or pass a python path as arg."
  echo "============================================================"
  exit 1
fi

# ---- load .env if present (KEY=VALUE, # comments) ------------
if [ -f "$PROJECT/.env" ]; then
  while IFS='=' read -r K V || [ -n "$K" ]; do
    case "$K" in ''|\#*) continue ;; esac
    K="$(echo "$K" | tr -d ' \t\r')"
    V="$(echo "$V" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//;s/[[:space:]]*#.*$//')"
    case "$K" in SESSION_SECRET) export SESSION_SECRET="$V" ;; PORT) export PORT="$V" ;; esac
  done < "$PROJECT/.env"
fi

PORT="${PORT:-8020}"
echo "============================================================"
echo "  Task Hub - task ledger and printing"
echo "============================================================"
echo "  Python : $PY"
echo "  Local  : http://127.0.0.1:$PORT"
echo "  LAN    : http://THIS-IP:$PORT"
echo "  Press Ctrl+C to stop the service."
echo "============================================================"
exec "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
