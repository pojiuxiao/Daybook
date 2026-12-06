"""全局配置读写（settings 表）。

审核模式等「后台可改、重启不丢」的配置项都走这里。读时带默认值，写时按 key 幂等
（没有就建，有就改 value），绝不覆盖管理员在后台改过的值以外的字段。
"""
from __future__ import annotations

from app.database import SessionLocal
from app.models import Setting

# key -> (默认 value, 默认 label)
DEFAULTS = {
    "approval_mode": ("self", "审核模式"),
    # 资产仓库科室（2026-12-05）：全院的出入库、送修、报废处置都归这个科室；
    # 其它科室只能对本院/本科室资产提「申领 / 报修 / 报废申请」。
    "asset_store_dept": ("", "资产仓库科室"),
}


def get_setting(key: str, default: str | None = None) -> str:
    from app.models import Setting as S

    db = SessionLocal()
    try:
        row = db.query(S).filter_by(key=key).first()
        if row is None:
            return default if default is not None else DEFAULTS.get(key, ("", ""))[0]
        return row.value
    finally:
        db.close()


def get_setting_row(key: str):
    """返回 Setting 对象（调用方负责会话管理），无则 None。"""
    return None  # 占位：需要会话时用 db.query(Setting)...，见 admin 路由


def set_setting(key: str, value: str, label: str = "", remark: str = "") -> None:
    db = SessionLocal()
    try:
        row = db.query(Setting).filter_by(key=key).first()
        if row is None:
            row = Setting(
                key=key,
                value=value,
                label=label or DEFAULTS.get(key, ("", ""))[1],
                remark=remark,
            )
            db.add(row)
        else:
            row.value = value
            if label:
                row.label = label
            if remark:
                row.remark = remark
        db.commit()
    finally:
        db.close()
