"""数据模型。

设计要点：
1. 事件（IncomingDoc）与任务（Task）是一对多 —— 一份文件拆成多个任务项。
2. 任务定义（TaskDef）与任务实例（Task）是模板与实例的关系 —— 周期性任务由此生成。
3. 任务之间可有一条父子链（parent_id）—— 用于整改任务回溯原任务。
4. 任务可挂多个阶段（TaskPhase）—— 用于多阶段推进型任务。
5. 所有状态变化都写办理记录（TaskLog），台账才可信。
6. 事件原件/附件真实落盘（DocFile）—— 库里存路径，文件在 data/archive 下，拷走目录即可查档。
7. 基础数据（Department / Staff / DictItem）由后台管理模块维护：
   Department/Staff 用 active 做"停用"（历史引用完整保留），DictItem 放纯展示型字典。
8. 任务类型（TaskType）持有一串固定步骤（TaskTypeStep）：一类任务 = 一套固定走法。
   选一次类型 → 自动铺出该任务的整套办理阶段，并按事件时限倒排各步截止日。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# ---------------------------------------------------------------- 字典常量

# 任务状态机（封闭流转，不允许跳级）
STATUS_LABELS = {
    "not_started": "未开始",
    "doing": "进行中",
    "reviewing": "待审核",
    "done": "已办结",
    "rectifying": "整改中",
    "archived": "已归档",
}

STATUS_FLOW = {
    "not_started": ["doing"],
    "doing": ["reviewing"],
    "reviewing": ["done", "doing"],  # 通过 → 已办结；不通过 → 退回办理中
    "done": ["rectifying", "archived"],  # 发现问题派生整改；无问题直接归档
    "rectifying": ["archived"],  # 整改复查通过 → 归档闭环
    "archived": [],
}

STATUS_TONE = {
    "not_started": "muted",
    "doing": "info",
    "reviewing": "warning",
    "done": "success",
    "rectifying": "warning",
    "archived": "muted",
}

PRIORITY_LABELS = {"high": "高", "mid": "中", "low": "低"}

# 事件重要程度：固定三档，台账里用标题底色区分；由事件拆出的任务继承同一底色
IMPORTANCE_LEVELS = ("一般", "重要", "紧急")
IMPORTANCE_TONE = {"重要": "imp-important", "紧急": "imp-urgent"}

# 台账图例配色：图例圆点与表格里的色标共用这一套（改这里，两处一起变）
# 密级/紧急程度的值来自字典表，字典里新增的档位取不到色时回退灰色
SECRECY_COLORS = {
    "公开": "#3B6D11",  # 绿
    "内部": "#185FA5",  # 蓝
    "秘密": "#e0a020",  # 橙
    "机密": "#d9534f",  # 红
    "绝密": "#A32D2D",  # 深红
}
URGENCY_COLORS = {"普通": "#c9c4ba", "加急": "#e0a020", "特急": "#d9534f"}
IMPORTANCE_COLORS = {"一般": "#c9c4ba", "重要": "#e0a020", "紧急": "#d9534f"}
LEVEL_COLOR_FALLBACK = "#c9c4ba"

# 密级用「序号格底色」表达：浅色底（与图例里的方块一致），深色留给圆点
SECRECY_BG_COLORS = {
    "公开": "#EAF3DE",  # 浅绿
    "内部": "#E6F1FB",  # 浅蓝
    "秘密": "#FAEEDA",  # 浅橙
    "机密": "#FCEBEB",  # 浅红
    "绝密": "#F6DADA",  # 稍深红
}

PERIOD_LABELS = {
    "none": "不重复",
    "day": "每日",
    "week": "每周",
    "month": "每月",
    "quarter": "每季",
    "half_year": "每半年",
    "year": "每年",
}

RELATION_LABELS = {
    "normal": "普通任务",
    "rectify": "派生整改",
    "followup": "后续推进",
}

# 事件存档文件的分类
FILE_CATEGORY_LABELS = {
    "original": "事件原件",
    "attachment": "事件附件",
    "evidence": "办理佐证",
}

LOG_ACTION_LABELS = {
    "create": "登记任务",
    "update": "修改信息",
    "dispatch": "交办",
    "progress": "更新进度",
    "submit": "提交审核",
    "finish": "办结",
    "return": "退回重办",
    "derive": "派生整改",
    "archive": "归档闭环",
    "phase": "阶段更新",
    "remark": "备注",
}


# ---------------------------------------------------------------- 基础数据


class Department(Base):
    """科室。"""

    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    # 停用：不出现在新建/交办的下拉框里，但历史任务照常显示（科室撤并时用）
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Staff(Base):
    """人员（办理人 / 督办人）。"""

    __tablename__ = "staffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40))
    dept: Mapped[str] = mapped_column(String(60), default="")
    role: Mapped[str] = mapped_column(String(20), default="handler")  # handler / supervisor / admin
    phone: Mapped[str] = mapped_column(String(30), default="")
    # 停用：人员调离后不再出现在下拉框，但其历史任务与办理记录完整保留
    active: Mapped[bool] = mapped_column(Boolean, default=True)


ROLE_LABELS = {
    "handler": "办理人",
    "supervisor": "督办人",
    "admin": "管理员",
}

# 人员角色可选项（后台管理页用）
ROLE_CHOICES = list(ROLE_LABELS.items())


class DictItem(Base):
    """可维护的字典项（密级、紧急程度……）。

    只放"纯展示型"的取值（密级、紧急程度），这些值不参与程序逻辑判断，
    所以后台怎么改都不会把状态机/筛选搞坏。

    参与逻辑判断的固定码（任务状态、优先级 high/mid/low、事件分类
    original/attachment/evidence）**不进本表**，见 DICT_FIXED_NOTE。
    """

    __tablename__ = "dict_items"
    __table_args__ = (UniqueConstraint("kind", "code", name="uq_dict_kind_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))  # secrecy / urgency
    code: Mapped[str] = mapped_column(String(60))  # 实际入库的值
    label: Mapped[str] = mapped_column(String(60))  # 界面显示
    sort: Mapped[int] = mapped_column(Integer, default=0)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)  # 新建表单的默认选中项
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    remark: Mapped[str] = mapped_column(String(200), default="")


# 可维护字典的分类（后台页用）
DICT_KINDS = [
    ("secrecy", "密级", "事件登记时的密级选项"),
    ("urgency", "紧急程度", "事件登记时的紧急程度选项"),
]

class TaskType(Base):
    """任务类型（后台基础数据里维护）。

    关键设计：**一类任务 = 一套固定的办理步骤**。

    例如「费用标准增加」这一类，天然就是"受理登记 → 成本测算 → 科室会签 →
    院领导审批 → 发文归档"这五步。把"类型 → 固定步骤"做成可维护的模板后，
    登记事件时选一次类型，整套阶段就自动铺好：既不用每次手打，也保证同类
    任务走法一致（这是质控能对得上口径的前提）。

    与上一版"全局阶段词库"的区别：步骤**从属于类型**，不同类型可以各自有
    叫"归档"的步骤，互不干扰。
    """

    __tablename__ = "task_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    remark: Mapped[str] = mapped_column(String(200), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    # 停用：不再出现在新建/拆解的下拉框里，已有任务与其阶段不受影响
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    steps: Mapped[list["TaskTypeStep"]] = relationship(
        back_populates="type", cascade="all, delete-orphan", order_by="TaskTypeStep.seq"
    )

    # ---- 展示辅助 ----
    @property
    def active_steps(self) -> list["TaskTypeStep"]:
        return [s for s in self.steps if s.active]

    @property
    def total_days(self) -> int:
        return sum(max(0, s.days or 0) for s in self.active_steps)

    @property
    def step_names(self) -> str:
        return " · ".join(s.name for s in self.active_steps)


class TaskTypeStep(Base):
    """任务类型下的一个固定步骤。套用时落到任务的办理阶段（TaskPhase）。

    带默认承办科室/责任人/预计天数：套用后按事件要求时限**倒排**各步截止日，
    基本不用再手工填时间。days 只用于排期，不参与任何状态判断。
    """

    __tablename__ = "task_type_steps"
    __table_args__ = (UniqueConstraint("type_id", "name", name="uq_type_step_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    type_id: Mapped[int] = mapped_column(ForeignKey("task_types.id"))
    seq: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(120))
    deliverable: Mapped[str] = mapped_column(String(300), default="")  # 默认交付物要求
    dept: Mapped[str] = mapped_column(String(60), default="")  # 默认承办科室
    owner: Mapped[str] = mapped_column(String(40), default="")  # 默认责任人
    days: Mapped[int] = mapped_column(Integer, default=0)  # 预计办理天数（排期用）
    remark: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    type: Mapped["TaskType"] = relationship(back_populates="steps")


# 不可维护的固定码：参与程序逻辑，改动会破坏状态机/筛选，只在后台页做展示说明
DICT_FIXED_NOTE = [
    {
        "name": "任务状态",
        "codes": "not_started / doing / reviewing / done / rectifying / archived",
        "why": "状态机封闭流转，改动会影响台账统计与流程校验",
    },
    {
        "name": "优先级",
        "codes": "high / mid / low",
        "why": "参与排序与筛选项值，仅显示名可在代码里调整",
    },
    {
        "name": "事件文件分类",
        "codes": "original / attachment / evidence",
        "why": "参与档案分类与检索",
    },
]


# ---------------------------------------------------------------- 事件


class IncomingDoc(Base):
    """收到的任务文件（事件）。"""

    __tablename__ = "incoming_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(80), default="")  # 文号
    title: Mapped[str] = mapped_column(String(300))
    source_org: Mapped[str] = mapped_column(String(120), default="")  # 事件单位
    received_date: Mapped[Optional[date]] = mapped_column(Date)  # 收文日期
    deadline: Mapped[Optional[date]] = mapped_column(Date)  # 要求上报时限
    secrecy: Mapped[str] = mapped_column(String(20), default="内部")  # 密级
    urgency: Mapped[str] = mapped_column(String(20), default="普通")  # 紧急程度
    importance: Mapped[str] = mapped_column(String(20), default="一般")  # 重要程度（一般/重要/紧急）
    supervisor: Mapped[str] = mapped_column(String(80), default="")  # 督办层级 / 督办人
    summary: Mapped[str] = mapped_column(Text, default="")  # 事件要求摘要
    remark: Mapped[str] = mapped_column(Text, default="")
    # 登记者（用户名）：只有登记人本人（或管理员）可以修改事件内容
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    tasks: Mapped[list["Task"]] = relationship(back_populates="doc")
    files: Mapped[list["DocFile"]] = relationship(
        back_populates="doc", cascade="all, delete-orphan", order_by="DocFile.id"
    )

    @property
    def task_count(self) -> int:
        return len(self.tasks)

    @property
    def importance_tone(self) -> str:
        """事件标题底色用的 CSS 类：一般=无色，重要=黄，紧急=红。"""
        return IMPORTANCE_TONE.get(self.importance or "", "")

    @property
    def secrecy_bg(self) -> str:
        """密级底色（序号格用）：公开浅绿 / 内部浅蓝 / 秘密浅橙 / 机密浅红。"""
        return SECRECY_BG_COLORS.get(self.secrecy or "", "")

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def originals(self) -> list["DocFile"]:
        """只看原件（正文）。"""
        return [f for f in self.files if f.category == "original"]

    @property
    def files_size(self) -> int:
        return sum(f.size or 0 for f in self.files)


# ---------------------------------------------------------------- 事件存档文件


class DocFile(Base):
    """事件原件 / 附件 / 办理佐证的真实文件。

    文件落在 data/archive/docs/<年>/doc<事件ID>/ 下，数据库里只存相对路径，
    这样整个目录拷走档案照样能打开。
    """

    __tablename__ = "doc_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("incoming_docs.id"))
    name: Mapped[str] = mapped_column(String(300))  # 原始文件名（含扩展名）
    stored_path: Mapped[str] = mapped_column(String(400), default="")  # 相对 ARCHIVE_DIR 的路径
    ext: Mapped[str] = mapped_column(String(20), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)  # 字节
    category: Mapped[str] = mapped_column(String(20), default="original")
    content_type: Mapped[str] = mapped_column(String(120), default="")
    checksum: Mapped[str] = mapped_column(String(40), default="")  # md5，用于查重与校验
    note: Mapped[str] = mapped_column(String(300), default="")
    uploader: Mapped[str] = mapped_column(String(40), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    doc: Mapped["IncomingDoc"] = relationship(back_populates="files")

    # ---- 展示辅助 ----
    @property
    def category_label(self) -> str:
        return FILE_CATEGORY_LABELS.get(self.category, self.category)

    @property
    def size_human(self) -> str:
        n = float(self.size or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024
        return f"{n:.1f} GB"

    @property
    def is_previewable(self) -> bool:
        from app.config import INLINE_EXTS

        return self.ext.lower() in INLINE_EXTS

    @property
    def kind_label(self) -> str:
        """文件类型标签：PDF / 图片 / Excel ..."""
        e = self.ext.lower()
        if e == ".pdf":
            return "PDF"
        if e in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"):
            return "图片"
        if e in (".doc", ".docx", ".wps", ".rtf"):
            return "Word"
        if e in (".xls", ".xlsx", ".et", ".csv", ".tsv"):
            return "表格"
        if e in (".ppt", ".pptx", ".dps"):
            return "演示"
        if e in (".zip", ".rar", ".7z"):
            return "压缩包"
        if e == ".ofd":
            return "OFD"
        return "文档"


# ---------------------------------------------------------------- 任务定义（模板）


class TaskDef(Base):
    """周期性任务定义。到期自动生成当期任务实例。"""

    __tablename__ = "task_defs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(200), default="")  # 来源依据（文号或制度）
    dept: Mapped[str] = mapped_column(String(60), default="")  # 责任科室
    owner: Mapped[str] = mapped_column(String(40), default="")  # 责任人
    # 任务类型：周期性任务（如「按月自查」）也能挂一套固定步骤，到期生成的实例自带阶段
    type_id: Mapped[Optional[int]] = mapped_column(ForeignKey("task_types.id"))
    period: Mapped[str] = mapped_column(String(20), default="month")  # day/week/month/quarter/half_year/year
    gen_day: Mapped[int] = mapped_column(Integer, default=1)  # 周期内第几天生成实例
    duration_days: Mapped[int] = mapped_column(Integer, default=20)  # 默认办理天数
    lead_days: Mapped[int] = mapped_column(Integer, default=5)  # 提前几天提醒
    deliverable: Mapped[str] = mapped_column(String(300), default="")  # 交付物要求
    # 办理阶段模板（选填）：每行一条「阶段名｜承办科室｜天数」，生成实例时自动铺成办理阶段
    phases_tpl: Mapped[str] = mapped_column(Text, default="")
    need_supervise: Mapped[bool] = mapped_column(Boolean, default=True)  # 是否需要督办
    content_tpl: Mapped[str] = mapped_column(Text, default="")  # 任务内容模板
    start_date: Mapped[Optional[date]] = mapped_column(Date)  # 生效开始
    end_date: Mapped[Optional[date]] = mapped_column(Date)  # 生效结束（空=长期）
    skip_periods: Mapped[str] = mapped_column(String(300), default="")  # 需跳过的期次，逗号分隔
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    remark: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    tasks: Mapped[list["Task"]] = relationship(back_populates="task_def")
    task_type: Mapped[Optional["TaskType"]] = relationship()


# ---------------------------------------------------------------- 任务实例


class Task(Base):
    """任务项。台账的一行就是一条任务。"""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)  # 任务编号 RW-2026-0031
    title: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text, default="")  # 任务内容描述
    deliverable: Mapped[str] = mapped_column(String(400), default="")  # 交付物要求
    standard: Mapped[str] = mapped_column(String(400), default="")  # 验收标准

    doc_id: Mapped[Optional[int]] = mapped_column(ForeignKey("incoming_docs.id"))
    def_id: Mapped[Optional[int]] = mapped_column(ForeignKey("task_defs.id"))
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tasks.id"))  # 派生自哪条任务
    # 任务类型（如「费用标准增加」）：决定这条任务该走哪套固定步骤
    type_id: Mapped[Optional[int]] = mapped_column(ForeignKey("task_types.id"))
    period_label: Mapped[str] = mapped_column(String(30), default="")  # 期次 2026-09

    relation: Mapped[str] = mapped_column(String(20), default="normal")  # normal/rectify/followup
    dept: Mapped[str] = mapped_column(String(60), default="")  # 责任科室
    owner: Mapped[str] = mapped_column(String(40), default="")  # 责任人
    co_depts: Mapped[str] = mapped_column(String(200), default="")  # 配合科室
    priority: Mapped[str] = mapped_column(String(10), default="mid")  # high/mid/low

    issue_date: Mapped[Optional[date]] = mapped_column(Date)  # 下达日期
    due_date: Mapped[Optional[date]] = mapped_column(Date)  # 完成时限（空=常态化）
    finish_date: Mapped[Optional[date]] = mapped_column(Date)  # 办结日期

    status: Mapped[str] = mapped_column(String(20), default="not_started")
    progress: Mapped[int] = mapped_column(Integer, default=0)  # 0-100

    remark: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    doc: Mapped[Optional["IncomingDoc"]] = relationship(back_populates="tasks")
    task_def: Mapped[Optional["TaskDef"]] = relationship(back_populates="tasks")
    task_type: Mapped[Optional["TaskType"]] = relationship()
    parent: Mapped[Optional["Task"]] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list["Task"]] = relationship(back_populates="parent")

    phases: Mapped[list["TaskPhase"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskPhase.seq"
    )
    logs: Mapped[list["TaskLog"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskLog.id"
    )
    attachments: Mapped[list["TaskAttachment"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskAttachment.id"
    )
    files: Mapped[list["TaskFile"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskFile.id"
    )

    # ---- 展示辅助 ----
    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def status_tone(self) -> str:
        return STATUS_TONE.get(self.status, "muted")

    @property
    def priority_label(self) -> str:
        return PRIORITY_LABELS.get(self.priority, self.priority)

    @property
    def importance(self) -> str:
        """继承所属事件的重要程度（事件登记时选的）；没有挂事件的周期任务为空。"""
        return (self.doc.importance or "") if self.doc else ""

    @property
    def importance_tone(self) -> str:
        """任务标题底色：与所属事件保持同一种颜色。"""
        return IMPORTANCE_TONE.get(self.importance, "")

    @property
    def secrecy_bg(self) -> str:
        """序号格底色：与所属事件同一密级颜色；没挂事件的为空。"""
        return (self.doc.secrecy_bg or "") if self.doc else ""

    @property
    def relation_label(self) -> str:
        return RELATION_LABELS.get(self.relation, self.relation)

    @property
    def type_label(self) -> str:
        """任务类型名。类型被改名时这里自动跟着变（存的是外键，不是名字）。"""
        return self.task_type.name if self.task_type else ""

    @property
    def is_overdue(self) -> bool:
        if self.status in ("done", "archived"):
            return False
        return bool(self.due_date and self.due_date < date.today())

    @property
    def days_left(self) -> Optional[int]:
        if not self.due_date:
            return None
        return (self.due_date - date.today()).days

    @property
    def chain(self) -> list["Task"]:
        """整条任务链（从根任务到末梢）。"""
        root = self
        seen = set()
        while root.parent is not None and root.parent_id not in seen:
            seen.add(root.id)
            root = root.parent

        chain: list[Task] = []

        def walk(node: "Task") -> None:
            chain.append(node)
            for child in sorted(node.children, key=lambda x: x.id):
                if child.id not in seen:
                    seen.add(child.id)
                    walk(child)

        walk(root)
        return chain


class TaskPhase(Base):
    """任务阶段（多阶段推进型任务用）。"""

    __tablename__ = "task_phases"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    seq: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(120))
    dept: Mapped[str] = mapped_column(String(60), default="")  # 承办科室（套用类型步骤时带出来）
    owner: Mapped[str] = mapped_column(String(40), default="")
    due_date: Mapped[Optional[date]] = mapped_column(Date)
    finish_date: Mapped[Optional[date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="not_started")
    deliverable: Mapped[str] = mapped_column(String(300), default="")
    # 办理结果：这一步实际办成了什么（如"已出测算表，会签意见 3 条"），打印详情单时展示
    result: Mapped[str] = mapped_column(Text, default="")

    task: Mapped["Task"] = relationship(back_populates="phases")


class TaskLog(Base):
    """办理记录。谁、什么时候、做了什么。"""

    __tablename__ = "task_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    action: Mapped[str] = mapped_column(String(20), default="remark")
    content: Mapped[str] = mapped_column(Text, default="")
    operator: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    task: Mapped["Task"] = relationship(back_populates="logs")

    @property
    def action_label(self) -> str:
        return LOG_ACTION_LABELS.get(self.action, self.action)


class TaskAttachment(Base):
    """佐证材料。"""

    __tablename__ = "task_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    name: Mapped[str] = mapped_column(String(200))  # 材料名称
    stored_name: Mapped[str] = mapped_column(String(200), default="")  # 实际存储文件名
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / uploaded
    uploaded_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    task: Mapped["Task"] = relationship(back_populates="attachments")
    files: Mapped[list["TaskFile"]] = relationship(
        back_populates="attachment", cascade="all, delete-orphan", order_by="TaskFile.id"
    )

    # ---- 展示辅助 ----
    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def files_size(self) -> int:
        return sum(f.size or 0 for f in self.files)

    @property
    def status_label(self) -> str:
        return "已交" if self.status == "uploaded" else "待交"


class TaskFile(Base):
    """任务佐证材料的真实文件。

    文件落在 data/archive/tasks/task<任务ID>/ 下，库里只存相对路径。
    attachment_id 为空表示"未归入某个材料项"的通用佐证。
    """

    __tablename__ = "task_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    attachment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("task_attachments.id"))
    name: Mapped[str] = mapped_column(String(300))  # 原始文件名（含扩展名）
    stored_path: Mapped[str] = mapped_column(String(400), default="")  # 相对 ARCHIVE_DIR
    ext: Mapped[str] = mapped_column(String(20), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str] = mapped_column(String(120), default="")
    checksum: Mapped[str] = mapped_column(String(40), default="")  # md5
    note: Mapped[str] = mapped_column(String(300), default="")
    uploader: Mapped[str] = mapped_column(String(40), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    task: Mapped["Task"] = relationship(back_populates="files")
    attachment: Mapped[Optional["TaskAttachment"]] = relationship(back_populates="files")

    # ---- 展示辅助 ----
    @property
    def size_human(self) -> str:
        from app.services.archive import human_size

        return human_size(self.size)

    @property
    def is_previewable(self) -> bool:
        from app.config import INLINE_EXTS

        return self.ext.lower() in INLINE_EXTS

    @property
    def kind_label(self) -> str:
        """文件类型标签：PDF / 图片 / Word / 表格 / 演示 / 压缩包 / 文件。"""
        e = self.ext.lower()
        if e == ".pdf":
            return "PDF"
        if e == ".ofd":
            return "OFD"
        if e in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"):
            return "图片"
        if e in (".doc", ".docx", ".wps", ".rtf"):
            return "Word"
        if e in (".xls", ".xlsx", ".et", ".csv", ".tsv"):
            return "表格"
        if e in (".ppt", ".pptx", ".dps"):
            return "演示"
        if e in (".zip", ".rar", ".7z"):
            return "压缩包"
        return "文件"


# ---------------------------------------------------------------- 用户与权限

# 用户角色（三级）：管理员 / 特权用户 / 普通用户
USER_ROLE_LABELS = {
    "admin": "管理员",
    "privileged": "特权用户",
    "user": "普通用户",
}
USER_ROLE_CHOICES = list(USER_ROLE_LABELS.items())

# 后台功能模块（权限点）：特权用户按这些模块分别授权
PERM_MODULES = [
    ("depts", "科室维护"),
    ("staffs", "人员管理"),
    ("dicts", "字典维护"),
    ("types", "任务类型"),
    ("system", "系统运维"),
    ("backup", "备份管理"),
    ("danger", "危险操作"),
]
PERM_CODES = [c for c, _ in PERM_MODULES]
PERM_LABELS = {c: lbl for c, lbl in PERM_MODULES}


class User(Base):
    """系统登录用户（三级角色 + 模块授权）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    display_name: Mapped[str] = mapped_column(String(60), default="")
    role: Mapped[str] = mapped_column(String(20), default="user")  # admin/privileged/user
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    perms: Mapped[list["UserPerm"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", order_by="UserPerm.perm"
    )


class UserPerm(Base):
    """特权用户的模块授权（admin 全授权、user 无授权，本表只服务 privileged）。"""

    __tablename__ = "user_perms"
    __table_args__ = (UniqueConstraint("user_id", "perm", name="uq_user_perm"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    perm: Mapped[str] = mapped_column(String(20))
    user: Mapped["User"] = relationship(back_populates="perms")
