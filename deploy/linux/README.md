# Task Hub - Linux deployment

This folder holds the Linux launcher scripts. The application code
(`app/`, `templates/`, `static/`) is shared with Windows - no changes needed.

## Quick start

```bash
# 1) first-time setup (creates .venv, installs deps, seeds DB)
./deploy/linux/setup.sh

# 2) start the service in the foreground
./deploy/linux/run.sh

# 3) or register it as a systemd service (auto start on boot)
sudo ./deploy/linux/install_service.sh
```

Then open `http://SERVER-IP:8020` in a browser.

## Requirements

- Python 3.10+ with `venv` and `pip`
  - Ubuntu/Debian: `sudo apt install python3 python3-venv python3-pip`
  - CentOS/RHEL:  `sudo yum install python3 python3-pip`
- Network access for first install (or place `.whl` files in `deploy/wheels/`)

## All scripts

| Script | Purpose |
|---|---|
| `setup.sh` | First-time setup: venv + dependencies + database |
| `run.sh` | Start the service in the foreground |
| `init_db.sh` | Reset database to sample data (asks for confirmation) |
| `check_env.sh` | Read-only environment diagnostic |
| `install_service.sh` | Register as systemd service (needs root) |
| `uninstall_service.sh` | Remove systemd service (needs root) |

## Service management

```bash
systemctl status taskhub
sudo systemctl restart taskhub
journalctl -u taskhub -f
```

## Notes

- `PORT` and `SESSION_SECRET` come from `.env` in the project root.
- Data lives in `data/`. Copy that folder to migrate to another machine.
- These are plain text scripts with LF endings. If you edited them on
  Windows, run `sed -i 's/\r$//' deploy/linux/*.sh` before use.
