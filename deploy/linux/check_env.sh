#!/usr/bin/env bash
# ============================================================
#  Task Hub - environment check (Linux, read only)
#  ASCII only, LF line endings.
#  Usage: ./deploy/linux/check_env.sh
# ============================================================
set -u
cd "$(dirname "$0")/../.." || exit 1  # deploy/linux -> project root
PROJECT="$(pwd)"

echo "============================================================"
echo "  Task Hub - Environment Check (Linux)"
echo "============================================================"
echo "  Project : $PROJECT"
echo "============================================================"

PY=""
if [ -x "$PROJECT/.venv/bin/python" ]; then PY="$PROJECT/.venv/bin/python"; fi
if [ -z "$PY" ] && command -v python3 >/dev/null 2>&1; then PY="$(command -v python3)"; fi
if [ -z "$PY" ]; then
  echo "  [!!] Python not found. Install python3 via your package manager."
  exit 1
fi
echo "Using interpreter: $PY"
echo ""
"$PY" deploy/check_env.py
RC=$?
echo ""
if [ "$RC" = "0" ]; then
  echo "Environment check PASSED. Next: ./deploy/linux/setup.sh"
else
  echo "Environment check FAILED (exit=$RC). Fix the items above, then retry."
fi
exit "$RC"
