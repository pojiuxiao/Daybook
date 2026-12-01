#!/usr/bin/env bash
# ============================================================
#  Task Hub - register as a systemd service (Linux, auto start)
#  ASCII only, LF line endings.
#
#  Mirrors deploy/install_service.bat. Generates the unit file
#  with absolute paths (systemd does not expand ~ or $PWD).
#
#  Usage: sudo ./deploy/linux/install_service.sh
# ============================================================
set -u
cd "$(dirname "$0")/../.." || exit 1  # deploy/linux -> project root
PROJECT="$(pwd)"
SVC="taskhub"
PY="$PROJECT/.venv/bin/python"

echo "============================================================"
echo "  Task Hub - Install systemd service"
echo "============================================================"
echo "  Project : $PROJECT"
echo "  Service : $SVC"
echo "============================================================"

# ---- root check ----------------------------------------------
if [ "$(id -u)" != "0" ]; then
  echo "  [!!] This script must run as root."
  echo "       sudo ./deploy/linux/install_service.sh"
  exit 1
fi

# ---- venv must exist -----------------------------------------
if [ ! -x "$PY" ]; then
  echo "  [!!] Virtual environment not found: $PY"
  echo "       Run ./deploy/linux/setup.sh first."
  exit 1
fi

# ---- read PORT from .env (default 8020) -----------------------
PORT="8020"
if [ -f "$PROJECT/.env" ]; then
  while IFS='=' read -r K V || [ -n "$K" ]; do
    [ "$K" = "PORT" ] && PORT="$(echo "$V" | tr -d ' \t\r')"
  done < "$PROJECT/.env"
fi
case "$PORT" in ''|*[!0-9]*) PORT="8020" ;; esac

# ---- strip CR from .env (systemd treats CR as part of value) --
if [ -f "$PROJECT/.env" ]; then
  sed -i 's/\r$//' "$PROJECT/.env"
fi

# ---- write the unit -------------------------------------------
UNIT="/etc/systemd/system/${SVC}.service"
echo "[1/3] Writing unit: $UNIT"
cat > "$UNIT" <<EOF
[Unit]
Description=Task Hub (task ledger and printing)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$PROJECT
EnvironmentFile=-$PROJECT/.env
ExecStart=$PY -m uvicorn app.main:app --host 0.0.0.0 --port $PORT
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# ---- enable + start -------------------------------------------
echo "[2/3] Reloading systemd and enabling service ..."
systemctl daemon-reload
systemctl enable "$SVC" >/dev/null 2>&1
systemctl restart "$SVC"

echo "[3/3] Status:"
systemctl --no-pager status "$SVC" 2>&1 | head -20

echo ""
echo "============================================================"
echo "  Service installed : $SVC"
echo "============================================================"
echo "  Start   : sudo systemctl start $SVC"
echo "  Stop    : sudo systemctl stop $SVC"
echo "  Status  : systemctl status $SVC"
echo "  Logs    : journalctl -u $SVC -f"
echo "  Uninstall: sudo ./deploy/linux/uninstall_service.sh"
echo "============================================================"
