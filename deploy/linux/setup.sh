#!/usr/bin/env bash
# ============================================================
#  Task Hub - first time setup (Linux)
#  ASCII only, LF line endings.
#
#  Creates .venv, installs dependencies, seeds the database.
#  A thin wrapper over deploy/install.py - no Windows paths.
#
#  Usage:
#    ./deploy/linux/setup.sh
#    ./deploy/linux/setup.sh /usr/bin/python3.11   explicit interpreter
# ============================================================
set -u
cd "$(dirname "$0")/../.." || exit 1  # deploy/linux -> project root
PROJECT="$(pwd)"

echo "============================================================"
echo "  Task Hub - setup (Linux)"
echo "============================================================"
echo "  Folder : $PROJECT"
echo "============================================================"

# ---- locate a base python ------------------------------------
BASEPY="${1:-}"
if [ -z "$BASEPY" ]; then
  if command -v python3 >/dev/null 2>&1; then
    BASEPY="$(command -v python3)"
  elif command -v python >/dev/null 2>&1; then
    BASEPY="$(command -v python)"
  fi
fi
if [ -z "$BASEPY" ] || [ ! -x "$BASEPY" ]; then
  echo ""
  echo "  [ERROR] Base Python not found."
  echo "  FIX 1 - install Python 3.10+ (python3) via your package manager:"
  echo "          Ubuntu/Debian : sudo apt install python3 python3-venv python3-pip"
  echo "          CentOS/RHEL   : sudo yum install python3 python3-pip"
  echo "  FIX 2 - pass the interpreter path: ./deploy/linux/setup.sh /usr/bin/python3"
  echo ""
  exit 1
fi

echo "      Python  : $BASEPY"
"$BASEPY" -c 'import sys;v=sys.version_info;sys.exit(0 if v>=(3,10) else 2)' 2>/dev/null
if [ "$?" = "2" ]; then
  echo "  [ERROR] Python 3.10 or newer is required."
  exit 1
fi

# ---- hand over to the cross-platform installer ----------------
"$BASEPY" deploy/install.py --python "$BASEPY" --port 8020
RC=$?

echo ""
if [ "$RC" = "0" ]; then
  echo "============================================================"
  echo "  Setup finished."
  echo "============================================================"
  echo "  Start service : ./deploy/linux/run.sh"
  echo "  Boot service  : sudo ./deploy/linux/install_service.sh"
  echo "============================================================"
else
  echo "  [ERROR] Setup failed (exit=$RC). See messages above."
fi
exit "$RC"
