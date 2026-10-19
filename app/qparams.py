"""查询参数安全转换。

背景：筛选表单是 GET 全量提交，空下拉框会变成 `type_id=`（空串）。
FastAPI 对声明为 `int | None` 的查询参数**不把空串当 None**，
会直接抛 422 int_parsing（2026-10-16 任务台账实报）。
所有来自查询串的整型参数一律声明为 `str`，再用 qint 转换。
"""

from __future__ import annotations


def qint(raw: str | None) -> int | None:
    """空串 / 非数字一律按「未填」处理，返回 None。"""
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None
