"""事件（收文）的公共查询：专题分组与专题册数据。

专题（2026-12-09，大杨要求）：
    把若干事件归到同一条工作线上（如「2026 医保基金自查自纠」），
    打印中心据此出「专题册」——一个专题下的事件 + 各自拆出的任务，装订成一份。

专题的存储方式（2026-12-09 二次改版，大杨要求）：
    **先建档、再选择**。专题名存在字典表 dict_items(kind='topic')，事件表
    incoming_docs.topic 存的是专题名（与字典 code 一致）。
    最初的 datalist 自由填写方案被否掉了——手填打错一个字就会裂成两个桶，
    打印时凑不齐，等于白建。现在表单是下拉选择，缺的专题在表单里现建（自动建档），
    后台「字典维护 → 事件专题」可改名/停用，改名时同步历史事件（sync_history）。

为什么放在服务层而不是路由里：事件表单（下拉候选）、打印中心下拉、
专题册打印页三处都要用同一套口径（哪些事件算这个专题、私密怎么挡、任务怎么过滤），
分散写三份必然走偏。

「未归专题」用一个固定展示名兜住 topic 为空的老事件：
    不兜的话，历史事件永远打不进任何专题册，也就等于永远没人回头补专题。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import DictItem, IncomingDoc
from app.services import task_service as svc

# topic 为空时在下拉与打印稿里的显示名（不是真实专题名，仅作分桶）
TOPIC_NONE = "（未归专题）"

# 字典表里专题的分类码
TOPIC_KIND = "topic"

# 表单下拉里「＋ 新建专题…」这一项的提交值。服务端收到它一律当作"没选"，
# 真正的名字从 new_topic 输入框取；用户开了 JS 就是显示输入框，关掉 JS 也不会写进库。
TOPIC_NEW = "__new__"


# ---------------------------------------------------------------- 专题清单

def topic_options(db: Session) -> list[str]:
    """表单下拉候选：**已建档的专题** ∪ 数据里出现过的专题名。

    - 已建档的排在前面（按后台维护的 sort），保证人工排的顺序有效
    - 只在老数据里出现过、没建档的补在后面（按使用次数倒序），
      否则这些事件一编辑就会被静默改成空专题
    - 「未建档」不自动入库：等它真的被选中保存时再建档，避免脏名字污染下拉

    只取名字、不带任何事件内容，所以不涉及私密可见性。
    """
    registered = [
        r.code.strip()
        for r in db.query(DictItem)
        .filter(DictItem.kind == TOPIC_KIND, DictItem.active.is_(True))
        .order_by(DictItem.sort, DictItem.id)
        .all()
        if (r.code or "").strip()
    ]
    used_rows = (
        db.query(IncomingDoc.topic, func.count(IncomingDoc.id))
        .filter(IncomingDoc.topic.isnot(None), IncomingDoc.topic != "")
        .group_by(IncomingDoc.topic)
        .all()
    )
    used = {
        str(r[0]).strip(): r[1] for r in used_rows if (r[0] or "").strip()
    }
    names = list(registered)
    for name, _cnt in sorted(used.items(), key=lambda kv: (-kv[1], kv[0])):
        if name not in names:
            names.append(name)
    return names


def ensure_topic(db: Session, name: str) -> str:
    """确保专题名在字典里有一档，返回规范化后的名字（空名返回空串）。

    允许"登记时现建专题"：否则第一次用某个专题就卡死在流程里，逼着人先去后台。
    但建过一次之后就进下拉，后面只能选，不会因为手抖写成两个名字。
    """
    name = (name or "").strip()[:80]
    if not name:
        return ""
    exists = (
        db.query(DictItem)
        .filter(DictItem.kind == TOPIC_KIND, DictItem.code == name)
        .first()
    )
    if exists:
        # 停用过的专题被重新选用 → 自动恢复，否则表单下拉里看不到它但数据里还有
        if not exists.active:
            exists.active = True
            db.flush()
        return name
    nxt = (
        db.query(func.max(DictItem.sort)).filter(DictItem.kind == TOPIC_KIND).scalar()
        or 0
    ) + 1
    db.add(
        DictItem(
            kind=TOPIC_KIND,
            code=name,
            label=name,
            sort=nxt,
            remark="事件登记时新建",
        )
    )
    db.flush()
    return name


def resolve_topic(db: Session, topic: str, new_topic: str = "") -> str:
    """表单提交的专题 → 最终入库的专题名。

    优先级：new_topic（现建） > 下拉选项。下拉选到「＋ 新建专题…」但没填名字，
    按"不归专题"处理，绝不把 __new__ 写进库。
    """
    picked = (topic or "").strip()
    if picked == TOPIC_NEW:
        picked = ""
    name = (new_topic or "").strip() or picked
    return ensure_topic(db, name) if name else ""



def topic_overview(db: Session, user: Optional[dict] = None) -> list[dict]:
    """打印中心下拉：每个专题的事件数（含「未归专题」一档）。

    数量按**当前用户可见的事件**统计，保证下拉里写的「3 件」和点进去看到的条数一致
    （私密事件不在允许名单里的人不该被算出来）。
    """
    user = user or {}
    buckets: dict[str, int] = {}
    for d in db.query(IncomingDoc).all():
        if not svc.can_view_doc(user, d):
            continue
        key = (d.topic or "").strip() or TOPIC_NONE
        buckets[key] = buckets.get(key, 0) + 1
    rows = [{"name": k, "count": v} for k, v in buckets.items()]
    # 「未归专题」永远排最后：它是兜底分桶，不该跟真实专题抢位置
    rows.sort(key=lambda r: (r["name"] == TOPIC_NONE, -r["count"], r["name"]))
    return rows


# ---------------------------------------------------------------- 专题册数据

def docs_of_topic(db: Session, topic: str) -> list[IncomingDoc]:
    """某专题下的事件，按收文日期**正序**（专题册要按时间顺着读，不是倒序翻旧账）。"""
    topic = (topic or "").strip()
    q = db.query(IncomingDoc)
    if not topic or topic == TOPIC_NONE:
        q = q.filter(or_(IncomingDoc.topic == "", IncomingDoc.topic.is_(None)))
    else:
        q = q.filter(IncomingDoc.topic == topic)
    return q.order_by(
        IncomingDoc.received_date.asc().nullslast(), IncomingDoc.id.asc()
    ).all()


def topic_bundle(db: Session, topic: str, user: Optional[dict] = None) -> dict:
    """专题册所需的全部数据：事件 + 各自的任务 + 统计。

    - 私密事件按人授权过滤（不在名单里的人看不到，也不会计入统计）
    - 任务沿用台账可见性（普通用户只看本科室相关），已归档任务**也带上**——
      专题册是归档复盘材料，缺了办完的活就成半本
    """
    user = user or {}
    vdept = svc.viewer_dept_for(user)
    docs = [d for d in docs_of_topic(db, topic) if svc.can_view_doc(user, d)]

    task_count = 0
    open_count = 0
    done_count = 0
    for d in docs:
        ts = svc.query_tasks(
            db,
            doc_id=d.id,
            view="all",
            include_archived=True,
            viewer_dept=vdept,
            viewer_user=user or None,
        )
        ts = [t for t in ts if svc.can_view_task(user, t, vdept)]
        # 挂在 ORM 对象上的纯展示属性（不入库），模板直接遍历
        d.print_tasks = ts
        task_count += len(ts)
        open_count += sum(1 for t in ts if t.status in svc.OPEN_STATUS)
        done_count += sum(1 for t in ts if t.status not in svc.OPEN_STATUS)

    name = (topic or "").strip()
    return {
        "topic": name or TOPIC_NONE,
        "is_none": (not name) or name == TOPIC_NONE,
        "docs": docs,
        "doc_count": len(docs),
        "task_count": task_count,
        "open_count": open_count,
        "done_count": done_count,
    }
