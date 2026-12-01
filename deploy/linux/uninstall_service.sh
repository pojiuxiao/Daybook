#!/usr/bin/env bash
# ============================================================
#  Task Hub - remove systemd service (Linux)
#  ASCII only, LF line endings.
#  Keeps the project files and data intact.
# ============================================================
set -u
SVC="taskhub"

if [ "$(id -u)" != "0" ]; then
  echo "  [!!] This script must run as root: sudo ./deploy/linux/uninstall_service.sh"
  exit 1
fi

systemctl stop "$SVC" >/dev/null 2>&1
systemctl disable "$SVC" >/dev/null 2>&1
rm -f "/etc/systemd/system/${SVC}.service"
systemctl daemon-reload
echo "Service '$SVC' removed. Project files and data were not touched."
