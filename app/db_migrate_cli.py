"""独立进程迁移入口。

升级时由 upgrade_service 用 subprocess 调起，保证跑的是磁盘上「新版本」的代码
（apply_package 所在的当前进程还是旧模块，import 到的是旧 db_migrate / 旧迁移）。

用法：
    python -m app.db_migrate_cli run       # 执行未执行的迁移，输出 JSON
    python -m app.db_migrate_cli status    # 输出迁移状态 JSON

退出码：run 全部成功为 0，有失败（或异常）为 1；status 永远 0。
"""
from __future__ import annotations

import argparse
import json
import sys

from app.services import db_migrate as m


def _out(d: dict) -> None:
    print(json.dumps(d, ensure_ascii=False))


def main() -> int:
    ap = argparse.ArgumentParser(description="任务管理系统 - 数据库迁移")
    ap.add_argument("cmd", choices=["run", "status"])
    args = ap.parse_args()

    if args.cmd == "status":
        _out(m.status())
        return 0

    # run
    try:
        r = m.run_pending(raise_on_error=True)
    except Exception as e:  # noqa: BLE001
        _out({"applied": [], "skipped": [], "error": f"迁移执行异常：{e}", "count": 0})
        return 1
    _out(r)
    return 1 if r.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
