#!/usr/bin/env bash
# ============================================================
#  Task Hub - reset the database to sample data (Linux)
#  ASCII only, LF line endings.
#  WARNING: this DELETES the current database.
# ============================================================
set -u
cd "$(dirname "$0")/../.." || exit 1  # deploy/linux -> project root
PROJECT="$(pwd)"

PY="$PROJECT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then PY="$(command -v python3)"; else PY=""; fi
fi
if [ -z "$PY" ]; then
  echo "  [ERROR] Python not found. Run ./deploy/linux/setup.sh first."
  exit 1
fi

echo "This will DELETE the existing database and rebuild sample data."
printf 'Type YES to continue: '
read -r CONFIRM
if [ "$CONFIRM" != "YES" ]; then
  echo "Cancelled."
  exit 0
fi

"$PY" -m app.seed --reset
echo ""
echo "Done. Now run ./deploy/linux/run.sh to start the service."
