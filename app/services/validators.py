"""表单语义校验：引用必须真实存在、日期区间必须合理。

为什么需要这一层（2026-10-26 建立）：

- 前端 `<select>` 只是"善意约束"。任何直提表单、脚本、旧版客户端、以后接的
  接口，都能把不存在的责任人写进  库。库里已经躺过 4 个"不在人员表"的名字，后果就是派单派不出去、
  审核流程找不到人。
- 下达日期与完成时限各自解析、从不交叉校验，于是能存出"时限早于下达"的任务。

约定：
- 所有函数返回 **错误文案**（`None` 表示通过），不抛异常、不写库、不 commit。
  路由自己决定是整批退回还是拼进 msg。
- 空值一律放行：允许"待指派"。真正的"必须有人"由归档前的完整性检查（G4）兜底，
  不在录入阶段卡人——录进来时人员可能还没定，这很正常。
"""

from __future__ import annotations

import difflib
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Department, Staff


def _suggest(name: str, names: list[str]) -> str:
    """输错名字时给一个相似名建议，比干巴巴的"不存在"有用得多。"""
    near = difflib.get_close_matches(name, names, n=1, cutoff=0.5)
    return f"，是不是「{near[0]}」？" if near else "，请从下拉框里选择。"


def check_owner(db: Session, owner: str) -> Optional[str]:
    """责任人必须是人员表里的人。

    - 空值放行（待指派）
    - **停用人员也放行**：调离的人名下还挂着历史任务，编辑那条任务时不能把人卡死
    """
    name = (owner or "").strip()
    if not name:
        return None
    names = [s.name for s in db.query(Staff).all()]
    if name in names:
        return None
    return f"责任人「{name}」不在人员表中{_suggest(name, names)}"


def check_dept(db: Session, dept: str) -> Optional[str]:
    """责任科室必须是科室表里的名称（停用的也放行，理由同责任人）。"""
    name = (dept or "").strip()
    if not name:
        return None
    names = [d.name for d in db.query(Department).all()]
    if name in names:
        return None
    return f"科室「{name}」不在科室表中{_suggest(name, names)}"


def check_date_range(
    due: Optional[date],
    issue: Optional[date] = None,
    *,
    issue_label: str = "下达日期",
    due_label: str = "完成时限",
) -> Optional[str]:
    """完成时限不得早于下达日期。任一为空则不校验。"""
    if due and issue and due < issue:
        return (
            f"{due_label}（{due.isoformat()}）早于{issue_label}（{issue.isoformat()}），"
            f"请核对后重新提交。"
        )
    return None


def check_task_fields(db: Session, *, owner: str = "", dept: str = "") -> Optional[str]:
    """责任人 + 科室一次校验，返回第一条错误。"""
    return check_owner(db, owner) or check_dept(db, dept)
