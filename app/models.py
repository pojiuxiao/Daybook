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

from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# ---------------------------------------------------------------- 字典常量

# 任务状态机（封闭流转，不允许跳级）
# 字典顺序 = 台账状态筛选下拉的显示顺序，所以整改的两个出口紧跟在「整改中」后面，
# 不放在末尾 —— 筛选时它们和整改中是一组，离得远反而找不到。
STATUS_LABELS = {
    "not_started": "未开始",
    "doing": "进行中",
    "reviewing": "待审核",
    "done": "已办结",
    "rectifying": "整改中",
    # 整改的两个出口（2026-12-07，HAND-03）：整改中原来只能一路走到归档，
    # 实际问题常卡在"既解决不了、又不该关掉"的中间地带，台账就烂在那里。
    # 给两个出口：暂搁置 = 主动挂起（可恢复整改）；无需整改 = 判定不用改，直接闭环。
    # 标签用「无需整改」而不是「已拒绝」，因为「已拒绝」和下面的「已退回」在台账里太像。
    "shelved": "暂搁置",
    "rect_denied": "无需整改",
    "rejected": "已退回",
    "resubmit": "重新提交",
    "archived": "已归档",
}

STATUS_FLOW = {
    "not_started": ["doing", "rejected"],  # 未开始：办理科室可「开始办理」或「拒收退回」——两步并列，办理前先决定接不接
    "doing": ["reviewing"],  # 进行中只可提交审核；拒收已前置到「未开始」步骤，开始后不再允许拒收
    "reviewing": ["done", "doing"],  # 通过 → 已办结；不通过 → 退回办理中
    "rejected": ["resubmit"],  # 被办理科室退回后，不再允许直接「开始办理」；须由责任科室重新提交，回到「未开始」后办理科室方可再次办理/拒收
    "done": ["rectifying", "archived"],  # 发现问题派生整改；无问题直接归档
    # 整改中三出口：复查通过 → 归档；暂时推不动 → 暂搁置；判定不用改 → 无需整改
    "rectifying": ["archived", "shelved", "rect_denied"],
    # 暂搁置是"挂起"不是"关闭"：随时可恢复整改，也可直接判定无需整改。
    # 不给它直达 archived —— 没整改完就归档等于把问题埋进历史库，这正是要防的。
    "shelved": ["rectifying", "rect_denied"],
    # 无需整改是有结论的状态，仍需归档才算闭环（归档闸照常校验，缺项可强制）
    "rect_denied": ["archived"],
    "archived": [],
}

STATUS_TONE = {
    "not_started": "muted",
    "doing": "info",
    "reviewing": "warning",
    "done": "success",
    "rectifying": "warning",
    "rejected": "danger",
    "resubmit": "warning",
    "archived": "muted",
    # 暂搁置刻意用 warning 而不是 muted：挂起要看得见，用灰色就变成"看起来已闭环"，
    # 那正是台账烂尾的起点。无需整改是有结论的收尾，用 muted 与已归档同色。
    "shelved": "warning",
    "rect_denied": "muted",
}

# 已收尾状态：不再算逾期、不再催办、不再算"未完成"。
# 单独拎成一个常量，是为了避免各处写死 ("done", "archived") 时漏掉整改的新出口——
# 漏一处就会出现"已判定无需整改却还在催办/还在算逾期"这种自相矛盾的页面。
CLOSED_STATUS = ("done", "archived", "rect_denied")

PRIORITY_LABELS = {"high": "高", "mid": "中", "low": "低"}

# 事件重要程度：固定三档，台账里用标题底色区分；由事件拆出的任务继承同一底色
IMPORTANCE_LEVELS = ("一般", "重要", "紧急")
IMPORTANCE_TONE = {"重要": "imp-important", "紧急": "imp-urgent"}

# 台账图例配色：图例圆点与表格里的色标共用这一套（改这里，两处一起变）
# 密级/紧急程度的值来自字典表。字典项在表单里提交的是 code（如 work/inner、
# limit/normal），但后台可随时改 label —— 所以颜色表按 code 查，同时兼容旧的
# 中文 label（公开/内部/秘密…，普通/加急/特急），避免老数据/出厂默认值失效。
# 两套口径都列在这里，图例与台账统一用同一个查找函数 level_color()。
SECRECY_COLORS = {
    # 出厂默认（旧 label）
    "公开": "#3B6D11",  # 绿
    "内部": "#185FA5",  # 蓝
    "秘密": "#e0a020",  # 橙
    "机密": "#d9534f",  # 红
    "绝密": "#A32D2D",  # 深红
    # 自定义字典（code + 当前 label）
    "inner": "#185FA5",       # 内部资料 → 蓝
    "内部资料": "#185FA5",
    "work": "#e0a020",        # 工作秘密 → 橙
    "工作秘密": "#e0a020",
}
URGENCY_COLORS = {
    "普通": "#c9c4ba", "加急": "#e0a020", "特急": "#d9534f",
    "normal": "#c9c4ba",      # 常规流转 → 灰
    "常规流转": "#c9c4ba",
    "limit": "#e0a020",       # 限时办结 → 橙
    "限时办结": "#e0a020",
}
IMPORTANCE_COLORS = {"一般": "#c9c4ba", "重要": "#e0a020", "紧急": "#d9534f"}
LEVEL_COLOR_FALLBACK = "#c9c4ba"

# 密级用「序号格底色」表达：浅色底（与图例里的方块一致），深色留给圆点
SECRECY_BG_COLORS = {
    "公开": "#EAF3DE",  # 浅绿
    "内部": "#E6F1FB",  # 浅蓝
    "秘密": "#FAEEDA",  # 浅橙
    "机密": "#FCEBEB",  # 浅红
    "绝密": "#F6DADA",  # 稍深红
    "inner": "#E6F1FB",       # 内部资料 → 浅蓝
    "内部资料": "#E6F1FB",
    "work": "#FAEEDA",        # 工作秘密 → 浅橙
    "工作秘密": "#FAEEDA",
}


def level_color(kind: str, value: str, *, bg: bool = False) -> str:
    """按 kind + 值取图例/表格色标，图例和台账共用，杜绝两边口径漂移。

    kind: 'secrecy' / 'urgency' / 'importance'。
    查不到（后台新增了字典档位还没配色）时回退灰色，绝不抛错。
    """
    if kind == "secrecy":
        table = SECRECY_BG_COLORS if bg else SECRECY_COLORS
    elif kind == "urgency":
        table = URGENCY_COLORS
    elif kind == "importance":
        table = IMPORTANCE_COLORS
    else:
        table = {}
    return table.get(value or "", LEVEL_COLOR_FALLBACK)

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
    "shelve": "暂搁置",
    "unshelve": "恢复整改",
    "deny_rectify": "判定无需整改",
    "archive": "归档闭环",
    "phase": "阶段更新",
    "urge": "催办",
    "remark": "备注",
}

# 操作日志（审计）用：对象类型与动作。与 LOG_ACTION_LABELS 分开，因为
# 办理记录是"跟着任务走"的，审计日志要覆盖人员 / 账号 / 事件这些非任务对象。
OP_ENTITY_LABELS = {
    "doc": "事件",
    "task": "任务",
    "issued": "发文",
    "user": "账号",
    "staff": "人员",
    "dept": "科室",
    "dict": "字典",
    "def": "周期定义",
    "module": "模块授权",
    "supplier": "供应商",
    "dispatch": "派单",
}
OP_ACTION_LABELS = {
    "create": "新增",
    "update": "修改",
    "delete": "删除",
    "toggle": "启停",
    "perms": "授权",
    "reset": "重置密码",
    "urge": "催收",
    "accept": "接单",
    "start": "开工",
    "submit": "提交验收",
    "finish": "验收通过",
    "void": "作废",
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
    # 发文权限（2026-11-30）：只有授权的科室才有「发文登记」菜单、才能发文
    can_issue: Mapped[bool] = mapped_column(Boolean, default=False)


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
    # 事件专题（2026-12-09，大杨要求）：专题由「自由填写」改为「先建档、再选择」。
    # 原因是手填时打错一个字就会裂成两个桶（「医保自查」/「医保基金自查自纠」），
    # 打印专题册时凑不齐，改回来还得逐条修。建档后表单是下拉选择，
    # 需要新专题时在表单里现建（或来本页建），从此只有一套写法。
    ("topic", "事件专题", "事件登记时可选的工作线；同一专题的事件可在打印中心出专题册"),
    ("asset_category", "资产分类", "资产管理里的设备分类选项"),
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
        "codes": "not_started / doing / reviewing / done / rectifying / shelved / rect_denied / archived",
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
    # 专题（2026-12-09）：把若干事件归到同一条工作线上，例如「2026 医保基金自查自纠」。
    # 刻意用自由文本而不是字典表：专题是业务侧临时组合（跨年度、数量不定、常有新主题），
    # 做字典还要维护后台增删改；表单里用 datalist 补全已有专题，既好复用又不用管。
    topic: Mapped[str] = mapped_column(String(80), default="")
    summary: Mapped[str] = mapped_column(Text, default="")  # 事件要求摘要
    remark: Mapped[str] = mapped_column(Text, default="")
    # 登记者（用户名）：只有登记人本人（或管理员）可以修改事件内容
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    # 私密事件：仅登记人本人 + 指定的少数用户可见（管理员全局可见）；拆解出的任务继承此限制
    is_private: Mapped[bool] = mapped_column(Boolean, default=False)
    allowed_viewers: Mapped[str] = mapped_column(String(400), default="")  # 可查看用户名（逗号分隔，不含登记人本人）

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


# ---------------------------------------------------------------- 发文（2026-11-30）


class IssuedDoc(Base):
    """科室发出的文件（发文登记）。

    与事件（IncomingDoc）分开存：本科室发文 → 其他科室在「从发文导入」里看到 →
    一键导入时复制文字字段 + 附件，生成一条新的 IncomingDoc。
    """

    __tablename__ = "issued_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(80), default="")  # 文号
    title: Mapped[str] = mapped_column(String(300))
    issuer_dept: Mapped[str] = mapped_column(String(60), default="")  # 发文科室
    receive_depts: Mapped[str] = mapped_column(String(500), default="")  # 接收科室（逗号分隔）
    # 已接收（一键导入生成事件）的科室（逗号分隔，2026-11-30）：顶栏「发文待接收」按此判定
    received_depts: Mapped[str] = mapped_column(String(500), default="")
    issue_date: Mapped[Optional[date]] = mapped_column(Date)  # 发文日期
    deadline: Mapped[Optional[date]] = mapped_column(Date)  # 要求上报时限
    secrecy: Mapped[str] = mapped_column(String(20), default="内部")
    urgency: Mapped[str] = mapped_column(String(20), default="普通")
    importance: Mapped[str] = mapped_column(String(20), default="一般")
    summary: Mapped[str] = mapped_column(Text, default="")  # 发文要求摘要
    remark: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    # 由哪条事件导入而来（可选，便于追溯）
    source_doc_id: Mapped[Optional[int]] = mapped_column(Integer)

    files: Mapped[list["IssuedFile"]] = relationship(
        back_populates="issued", cascade="all, delete-orphan", order_by="IssuedFile.id"
    )

    @property
    def receive_list(self) -> list[str]:
        return [d.strip() for d in (self.receive_depts or "").split(",") if d.strip()]

    @property
    def received_list(self) -> list[str]:
        """已经一键导入过的接收科室；与 receive_list 同为逗号分隔字符串。"""
        return [d.strip() for d in (self.received_depts or "").split(",") if d.strip()]

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def files_size(self) -> int:
        return sum(f.size or 0 for f in self.files)

    @property
    def originals(self) -> list["IssuedFile"]:
        return [f for f in self.files if f.category == "original"]

    @property
    def importance_tone(self) -> str:
        return IMPORTANCE_TONE.get(self.importance or "", "")


class IssuedFile(Base):
    """发文原件 / 附件：落盘在 data/archive/issued/<年>/issued<ID>/ 下，库里存相对路径。"""

    __tablename__ = "issued_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    issued_id: Mapped[int] = mapped_column(ForeignKey("issued_docs.id"))
    name: Mapped[str] = mapped_column(String(300))
    stored_path: Mapped[str] = mapped_column(String(400), default="")
    ext: Mapped[str] = mapped_column(String(20), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    category: Mapped[str] = mapped_column(String(20), default="original")
    content_type: Mapped[str] = mapped_column(String(120), default="")
    checksum: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    uploader: Mapped[str] = mapped_column(String(40), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    issued: Mapped["IssuedDoc"] = relationship(back_populates="files")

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
    def kind_label(self) -> str:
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
    # 外部系统幂等键（REST API v1.1.0）：如 workmg:42。可空——网页手工建的留空，
    # SQLite 唯一索引里 NULL 互不冲突，不会被唯一约束卡住；写库时凭它去重。
    external_ref: Mapped[Optional[str]] = mapped_column(String(100), unique=True, default=None)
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
    handle_dept: Mapped[str] = mapped_column(String(60), default="")  # 办理科室（实际承办该任务的科室）
    # 提交审核的人（严审模式下用于排除"提交人自己审自己"）
    submitted_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    # 催办：由责任科室人员发起；记录催办次数与最近一次（最近催办人）
    urge_count: Mapped[int] = mapped_column(Integer, default=0)
    last_urge_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    urged_by: Mapped[str] = mapped_column(String(40), default="")
    priority: Mapped[str] = mapped_column(String(10), default="mid")  # high/mid/low

    # 私密：继承自私密事件；仅创建人 + 指定用户可见（管理员全局可见）
    is_private: Mapped[bool] = mapped_column(Boolean, default=False)
    allowed_viewers: Mapped[str] = mapped_column(String(400), default="")  # 可查看用户名（逗号分隔，不含创建人）
    created_by: Mapped[str] = mapped_column(String(40), default="")  # 任务创建人（事件登记人），私密可见性判定用
    # 实际拆解（录入）人：事件详情页「继续拆解」提交时记录当前登录用户，支撑「我的拆解」视图
    dissected_by: Mapped[str] = mapped_column(String(40), default="")
    # 办理科室拒收：rejected 状态下记录拒收理由与拒收人（理由必填）
    reject_reason: Mapped[str] = mapped_column(String(400), default="")
    rejected_by: Mapped[str] = mapped_column(String(40), default="")
    rejected_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=None)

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
        if self.status in CLOSED_STATUS:
            return False
        return bool(self.due_date and self.due_date < date.today())

    @property
    def is_backfill(self) -> bool:
        """补录：已办结，但办结日期早于今天（事后补登的历史任务）。

        正常办结的任务 finish_date 就是操作当天，不会命中；
        只有把过去办结的事今天补登进系统时，完成日期才会落在今天之前。
        """
        if self.status not in ("done", "archived"):
            return False
        return bool(self.finish_date and self.finish_date < date.today())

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


class TaskLink(Base):
    """任务之间的内容关联（无向边，双向可查；与 parent_id 派生链互不干扰）。

    2026-12-25 新增：有些任务没有派生关系，但内容上互相关联（同一件事、前后呼应、
    互相印证）。规范化存一条边：task_id 恒为较小 id，related_id 恒为较大 id，
    这样 A 关联 B 与 B 关联 A 是同一条记录，不会重复、取消一次两端同时消失。
    """

    __tablename__ = "task_links"
    __table_args__ = (
        UniqueConstraint("task_id", "related_id", name="uq_task_links_pair"),
        CheckConstraint("task_id < related_id", name="ck_task_links_order"),
        Index("ix_task_links_related", "related_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    related_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    note: Mapped[str] = mapped_column(String(200), default="")  # 关联说明（可选）
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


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


class OpLog(Base):
    """操作日志（审计用）：谁、什么时候、改了哪个对象的什么。

    和 TaskLog 的分工，别混：

    - `TaskLog` 是**办理痕迹**，跟着一件任务走，会打印进任务详情单；
    - `OpLog` 是**审计痕迹**，跨对象（事件 / 任务 / 账号 / 人员……），
      只给后台看，不进打印稿。

    为什么要单独一张表：事件和账号根本没有"任务"可挂，塞进 task_logs 只能造
    假 task_id。审计要的是"谁把密级从秘密改成了公开"，这种事跟任务无关。
    """

    __tablename__ = "op_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(String(20), default="")  # doc/task/user/staff/...
    entity_id: Mapped[int] = mapped_column(Integer, default=0)
    # 冗余存一份可读标识（文号+标题 / 任务编号 / 用户名）：对象删了以后日志还能看懂
    entity_label: Mapped[str] = mapped_column(String(200), default="")
    action: Mapped[str] = mapped_column(String(20), default="update")
    summary: Mapped[str] = mapped_column(String(300), default="")  # 一句话说清干了什么
    detail: Mapped[str] = mapped_column(Text, default="")  # 字段前后值："密级：内部 → 秘密"
    operator: Mapped[str] = mapped_column(String(60), default="")  # 操作人用户名
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def entity_label_text(self) -> str:
        return OP_ENTITY_LABELS.get(self.entity, self.entity)

    @property
    def action_label(self) -> str:
        return OP_ACTION_LABELS.get(self.action, self.action)


class TaskAttachment(Base):
    """佐证材料。"""

    __tablename__ = "task_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    name: Mapped[str] = mapped_column(String(200))  # 材料名称
    stored_name: Mapped[str] = mapped_column(String(200), default="")  # 实际存储文件名
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / uploaded
    # 是否必交（2026-12-02）：拆解时勾选的交付物 = 必交，办结前必须上传佐证。
    # 默认 False —— 老库已有材料项一律「选交」，不会被新校验卡住历史任务。
    required: Mapped[bool] = mapped_column(Boolean, default=False)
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

    @property
    def required_label(self) -> str:
        """必交/选交标签文案（模板里直接用）。"""
        return "必交" if self.required else "选交"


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
# 后台模块权限点。
# 2026-10-26 合并：原「科室维护 depts」并入「人员与科室 staffs」—— 科室页面已经是
# 人员管理页里的一个标签，拆成两个权限点只会出现「能看人员、改不了科室」的别扭组合。
PERM_MODULES = [
    ("staffs", "人员与科室"),
    ("dicts", "字典维护"),
    ("types", "任务类型"),
    ("assets", "资产管理"),
    ("system", "系统运维"),
    ("backup", "备份管理"),
    ("danger", "危险操作"),
]
PERM_CODES = [c for c, _ in PERM_MODULES]
PERM_LABELS = {c: lbl for c, lbl in PERM_MODULES}

# 历史权限码 → 现行权限码。老库的 user_perms 里可能还留着 depts，
# 读权限时统一折算，避免升级后老账号「授权记录明明在、却进不去页面」。
PERM_ALIASES = {"depts": "staffs"}


def normalize_perms(perms) -> set:
    """把历史权限码折算成现行码（depts → staffs），其余原样保留。"""
    return {PERM_ALIASES.get(p, p) for p in perms}


class User(Base):
    """系统登录用户（三级角色 + 模块授权）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    display_name: Mapped[str] = mapped_column(String(60), default="")
    role: Mapped[str] = mapped_column(String(20), default="user")  # admin/privileged/user
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # 关联人员（2026-10-26）：账号代表的那位在编人员，为审核流程铺垫。
    # 可空 —— 纯管理账号（如信息科运维）不一定对应办理人；一个人员最多绑一个账号（唯一索引兜底）。
    staff_id: Mapped[Optional[int]] = mapped_column(ForeignKey("staffs.id"))
    # 个人 UI 主题偏好（2026-11-04）：default / dark / medical，存账号、互不干扰
    theme: Mapped[str] = mapped_column(String(20), default="default")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    perms: Mapped[list["UserPerm"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", order_by="UserPerm.perm"
    )
    staff: Mapped[Optional["Staff"]] = relationship()

    @property
    def staff_name(self) -> str:
        """关联人员姓名，未关联为空串。"""
        return (self.staff.name or "") if self.staff else ""

    @property
    def dept(self) -> str:
        """关联人员所在科室（未关联为空）—— 审核流程按科室找审核人时用。"""
        return (self.staff.dept or "") if self.staff else ""


class UserPerm(Base):
    """特权用户的模块授权（admin 全授权、user 无授权，本表只服务 privileged）。"""

    __tablename__ = "user_perms"
    __table_args__ = (UniqueConstraint("user_id", "perm", name="uq_user_perm"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    perm: Mapped[str] = mapped_column(String(20))
    user: Mapped["User"] = relationship(back_populates="perms")


# ---------------------------------------------------------------- 业务模块授权（2026-12-05）
# 口径：**权限跟着人员走，不跟账号走**。
#   users.role=admin / privileged → 业务模块全放行（沿用原三角色，不改）
#   users.role=user：
#       未关联人员            → 一个业务模块也不给（菜单隐藏 + 顶部提示绑定）
#       关联人员 staff.role=admin      → 全放行
#       关联人员 staff.role=supervisor → 本科室已开通模块（全部动作）
#       关联人员 staff.role=handler    → 本科室已开通 ∩ 本人被授权
# 已纳管的模块（2026-12-06 由「资产 + 发文」推到全站 7 个业务模块；
# 2026-12-22 新增第 8 个「供应商管理」）。
MODULE_LIST = [
    ("tasks", "任务台账"),
    ("docs", "事件登记"),
    ("issued", "发文登记"),
    ("assets", "资产管理"),
    ("archive", "档案库"),
    ("defs", "周期任务定义"),
    ("print", "打印中心"),
    ("suppliers", "供应商管理"),
]
MODULE_CODES = [c for c, _ in MODULE_LIST]
MODULE_LABELS = {c: lbl for c, lbl in MODULE_LIST}
MODULE_DESC = {
    "tasks": "任务台账首页、任务详情、拆解与办理。关掉后首页只剩「可用模块」导航。",
    "docs": "事件登记，以及从发文一键导入生成事件。",
    "issued": "发文登记；接收科室可一键导入成事件。科室按需开通，如仅院办需要。",
    "assets": "资产台账、出入库、维修、报废。未授权时侧栏不显示入口。",
    "archive": "档案库查询与下载。",
    "defs": "周期任务定义（定时自动生成任务）。一般只给督办/管理员。",
    "print": "打印中心与各类打印稿。",
    "suppliers": "供应商档案、服务人员、保密协议与任务派单。协议扫描件敏感，建议只给相关科室。",
}


class DeptModule(Base):
    """科室可用的业务模块（科室层授权，督办自动拥有本科室已开通的全部模块）。"""

    __tablename__ = "dept_modules"
    __table_args__ = (UniqueConstraint("dept", "module", name="uq_dept_module"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    dept: Mapped[str] = mapped_column(String(60))
    module: Mapped[str] = mapped_column(String(20))


class StaffModule(Base):
    """办理人可用的业务模块（人员层授权，只对 staff.role=handler 生效）。"""

    __tablename__ = "staff_modules"
    __table_args__ = (UniqueConstraint("staff_id", "module", name="uq_staff_module"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staffs.id"))
    module: Mapped[str] = mapped_column(String(20))


class AiToken(Base):
    """AI 助手（MCP）专用访问令牌：替代统一代理账号，按人分权。

    - 一人可有多把（不同设备），可单独撤销，不与登录密码联动。
    - prefix 是明文前 10 位（含 tm_ 前缀），仅用于快速定位候选，不是秘密。
    - token_hash 复用 auth.hash_password 的 PBKDF2 加盐哈希，明文只在生成时显示一次。
    - revoked / 用户 active 任一失效，令牌立即不可用（MCP 每次调用都重验）。
    """

    __tablename__ = "ai_tokens"
    __table_args__ = (Index("ix_ai_tokens_prefix", "prefix"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(60), default="")  # 设备/用途备注
    prefix: Mapped[str] = mapped_column(String(20), default="")
    token_hash: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    user: Mapped["User"] = relationship()


class Setting(Base):
    """全局配置键值对。

    用来存「后台可改、重启/升级都不丢」的配置项，目前主要放审核模式：
    - approval_mode: "self"（科室自审，别的科室仅记录）/ "strict"（多科室真实审核会签）。
    存字符串值，按 value_type 在读写时转换。
    """

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(String(200), default="")
    value_type: Mapped[str] = mapped_column(String(20), default="str")  # str/int/bool
    label: Mapped[str] = mapped_column(String(60), default="")
    remark: Mapped[str] = mapped_column(String(200), default="")


class TaskApproval(Base):
    """审核 / 会签记录。

    严审模式下，任务涉及的相关科室（责任科室 + 各配合科室）各自由本科室督办人
    签批一次；全部签批通过才算正式办结。自审模式不强制会签，本表仍可用于留痕。
    """

    __tablename__ = "task_approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer, index=True)
    dept: Mapped[str] = mapped_column(String(60), default="")  # 本次签批对应的科室
    approver_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    approver_name: Mapped[str] = mapped_column(String(60), default="")
    decision: Mapped[str] = mapped_column(String(20), default="approved")  # approved/rejected
    comment: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


# ---------------------------------------------------------------- 资产管理（2026-12-04，v2 单据驱动）
#
# 设计要点：
# 1. 一物一编号：code 唯一，自动生成 ZC-年-0001；Excel 导入时沿用原编号。
# 2. 单据是账：所有出入库都开 AssetMove 单据（一单多台），明细 AssetMoveItem 挂具体资产。
#    direction=in/out，kind 区分采购/归还/维修返回入库、借用/送修/报废出库。
# 3. 状态是快照：Asset.status 由「最后一笔生效单据」推导，不手工改；主表只留当前值。
# 4. 审批：借用出库、报废出库要审批；其余单据登记即生效。
# 5. 单据只追加不修改：写错标作废（cancelled）+ 理由；已生效的走冲销单（reverse_of）。
# 6. 报废是终态：报废后不能再入库，误报废用冲销单恢复。
# 7. 归属用字符串 dept / custodian（与全站一致：改人员/科室不因外键断裂）。
# 8. 维修单 / 报废单保留，通过 move_id 关联对应出库单，过程和账分离。

ASSET_STATUS_LABELS = {
    "pending_in": "待入库",
    "in_stock": "闲置",
    "in_use": "在用",
    "borrowed": "借用",
    "repairing": "维修中",
    "pending_scrap": "待报废",
    "scrapped": "已报废",
}
ASSET_STATUS_TONE = {
    "pending_in": "warning",
    "in_stock": "muted",
    "in_use": "success",
    "borrowed": "info",
    "repairing": "warning",
    "pending_scrap": "danger",
    "scrapped": "muted",
}
# 状态胶囊顺序（总览筛选条按此排列）
ASSET_STATUS_ORDER = ("in_use", "in_stock", "repairing", "borrowed", "pending_scrap", "scrapped", "pending_in")
# kind -> (显示名, 方向, 是否需审批)
ASSET_MOVE_KINDS = {
    "purchase": ("采购入库", "in", False),
    "other_in": ("其他入库", "in", False),      # 盘盈/受赠/调入等
    "return": ("归还入库", "in", False),
    "repair_back": ("维修返回", "in", False),
    "issue": ("领用出库", "out", True),        # 长期配发给个人/科室
    "borrow": ("借用出库", "out", True),       # 临时借用，需归还
    "repair_send": ("送修出库", "out", False),
    "scrap": ("报废处置", "out", False),
}
ASSET_MOVE_STATUS_LABELS = {
    "pending": "待确认",
    "approved": "已完成",
    "rejected": "已驳回",
    "cancelled": "已作废",
    "reversed": "已冲销",
}
ASSET_ACTION_LABELS = {
    "create": "建档",
    "import": "批量导入",
    "edit": "修改信息",
    "move": "出入库",
    "reverse": "冲销",
    "repair": "维修",
    "scrap": "报废",
    "approve": "审批通过",
    "reject": "审批驳回",
    "cancel": "单据作废",
    "file_add": "上传附件",
    "file_delete": "删除附件",
    "delete": "删除资产",
}
REPAIR_STATUS_LABELS = {
    "repairing": "维修中",
    "accepting": "待验收",
    "done": "已完成",
    "cancelled": "已取消",
}
SCRAP_STATUS_LABELS = {
    "pending": "待审批",
    "approved": "待处置",
    "disposed": "已处置",
    "rejected": "已驳回",
}


class Asset(Base):
    """资产主档（一物一编号）。"""

    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("code", name="uq_assets_code"),
        Index("ix_assets_dept", "dept"),
        Index("ix_assets_status", "status"),
        Index("ix_assets_custodian", "custodian"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), default="")  # 资产编号 ZC-2026-0001
    name: Mapped[str] = mapped_column(String(120), default="")  # 资产名称
    category: Mapped[str] = mapped_column(String(60), default="")  # 分类（字典 asset_category）
    brand: Mapped[str] = mapped_column(String(60), default="")  # 品牌
    model: Mapped[str] = mapped_column(String(80), default="")  # 型号
    sn: Mapped[str] = mapped_column(String(80), default="")  # 序列号
    spec: Mapped[str] = mapped_column(String(300), default="")  # 规格配置
    purchase_date: Mapped[Optional[date]] = mapped_column(Date)
    purchase_price: Mapped[str] = mapped_column(String(30), default="")  # 购置金额（字符串，避免浮点误差）
    supplier: Mapped[str] = mapped_column(String(100), default="")  # 供应商
    warranty_until: Mapped[Optional[date]] = mapped_column(Date)  # 质保到期
    dept: Mapped[str] = mapped_column(String(60), default="")  # 归属科室
    location: Mapped[str] = mapped_column(String(100), default="")  # 存放位置
    ip: Mapped[str] = mapped_column(String(40), default="")  # IP 地址（网络设备用）
    mac: Mapped[str] = mapped_column(String(40), default="")  # MAC 地址
    status: Mapped[str] = mapped_column(String(20), default="pending_in")  # 快照，由生效单据推导
    expected_return: Mapped[Optional[date]] = mapped_column(Date)  # 借用预计归还日（到期提醒）
    last_move_id: Mapped[Optional[int]] = mapped_column(Integer)  # 最后一次生效单据 ID
    custodian: Mapped[str] = mapped_column(String(40), default="")  # 当前领用人（人员姓名）
    custodian_since: Mapped[Optional[date]] = mapped_column(Date)  # 本次领用日期
    remark: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    created_by: Mapped[str] = mapped_column(String(40), default="")

    @property
    def status_label(self) -> str:
        return ASSET_STATUS_LABELS.get(self.status, self.status)

    @property
    def warranty_state(self) -> str:
        """质保状态：none / ok / soon（60 天内到期）/ expired。"""
        if not self.warranty_until or self.status == "scrapped":
            return "none"
        today = date.today()
        if self.warranty_until < today:
            return "expired"
        if (self.warranty_until - today).days <= 60:
            return "soon"
        return "ok"


class AssetMove(Base):
    """出入库单据主表（一单多台，单据是账）。"""

    __tablename__ = "asset_moves"
    __table_args__ = (
        UniqueConstraint("code", name="uq_asset_moves_code"),
        Index("ix_asset_moves_kind", "kind"),
        Index("ix_asset_moves_status", "status"),
        Index("ix_asset_moves_date", "move_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), default="")  # 单据号 RK-年-0001 / CK-年-0001
    kind: Mapped[str] = mapped_column(String(20), default="purchase")  # 见 ASSET_MOVE_KINDS
    direction: Mapped[str] = mapped_column(String(4), default="in")  # in / out
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/approved/rejected/cancelled/reversed
    move_date: Mapped[Optional[date]] = mapped_column(Date)  # 单据日期
    expected_return: Mapped[Optional[date]] = mapped_column(Date)  # 借用预计归还日
    reason: Mapped[str] = mapped_column(String(500), default="")  # 事由
    operator: Mapped[str] = mapped_column(String(40), default="")  # 制单人
    approver: Mapped[str] = mapped_column(String(40), default="")
    approve_date: Mapped[Optional[date]] = mapped_column(Date)
    reject_reason: Mapped[str] = mapped_column(String(300), default="")
    cancel_reason: Mapped[str] = mapped_column(String(300), default="")  # 作废理由
    reverse_of: Mapped[Optional[int]] = mapped_column(Integer)  # 冲销的原单 ID
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    items: Mapped[list["AssetMoveItem"]] = relationship(
        back_populates="move", cascade="all, delete-orphan", order_by="AssetMoveItem.id"
    )

    @property
    def kind_label(self) -> str:
        return ASSET_MOVE_KINDS.get(self.kind, (self.kind, "", False))[0]

    @property
    def status_label(self) -> str:
        return ASSET_MOVE_STATUS_LABELS.get(self.status, self.status)

    @property
    def needs_approval(self) -> bool:
        return ASSET_MOVE_KINDS.get(self.kind, ("", "", False))[2]

    @property
    def effective(self) -> bool:
        """只有已生效且未被冲销的单据才影响资产状态。"""
        return self.status == "approved"


class AssetMoveItem(Base):
    """出入库单据明细（一台资产一行，记录生效前后的状态快照）。"""

    __tablename__ = "asset_move_items"
    __table_args__ = (
        Index("ix_asset_move_items_move", "move_id"),
        Index("ix_asset_move_items_asset", "asset_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    move_id: Mapped[int] = mapped_column(Integer, ForeignKey("asset_moves.id"), index=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    before_status: Mapped[str] = mapped_column(String(20), default="")
    after_status: Mapped[str] = mapped_column(String(20), default="")
    before_dept: Mapped[str] = mapped_column(String(60), default="")
    before_custodian: Mapped[str] = mapped_column(String(40), default="")
    before_expected: Mapped[Optional[date]] = mapped_column(Date)  # 冲销时精确回滚
    to_dept: Mapped[str] = mapped_column(String(60), default="")  # 借用/调拨目标科室
    to_user: Mapped[str] = mapped_column(String(40), default="")  # 借用领用人
    before_location: Mapped[str] = mapped_column(String(100), default="")  # 信息变更前存放位置（冲销用）
    to_location: Mapped[str] = mapped_column(String(100), default="")  # 信息变更后存放位置
    qty: Mapped[int] = mapped_column(Integer, default=1)  # 该行数量（按台登记，默认 1）
    party: Mapped[str] = mapped_column(String(100), default="")  # 供应商 / 领用人（来源去向）
    note: Mapped[str] = mapped_column(String(300), default="")

    move: Mapped["AssetMove"] = relationship(back_populates="items")


class AssetLog(Base):
    """资产流转日志（谁、何时、做了什么、从谁到谁）。"""

    __tablename__ = "asset_logs"
    __table_args__ = (Index("ix_asset_logs_asset", "asset_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(20), default="edit")
    detail: Mapped[str] = mapped_column(String(500), default="")
    from_dept: Mapped[str] = mapped_column(String(60), default="")
    to_dept: Mapped[str] = mapped_column(String(60), default="")
    from_user: Mapped[str] = mapped_column(String(40), default="")
    to_user: Mapped[str] = mapped_column(String(40), default="")
    operator: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def action_label(self) -> str:
        return ASSET_ACTION_LABELS.get(self.action, self.action)


class AssetRepair(Base):
    """维修单（送修 → 修好返回，全过程留痕）。"""

    __tablename__ = "asset_repairs"
    __table_args__ = (Index("ix_asset_repairs_asset", "asset_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    fault: Mapped[str] = mapped_column(String(500), default="")  # 故障描述
    reported_by: Mapped[str] = mapped_column(String(40), default="")  # 报修人
    report_date: Mapped[Optional[date]] = mapped_column(Date)
    vendor: Mapped[str] = mapped_column(String(100), default="")  # 维修方
    cost: Mapped[str] = mapped_column(String(30), default="")  # 维修费用
    result: Mapped[str] = mapped_column(String(500), default="")  # 维修结果
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/repairing/done/cancelled
    finished_date: Mapped[Optional[date]] = mapped_column(Date)
    send_move_id: Mapped[Optional[int]] = mapped_column(Integer)  # 关联送修出库单
    back_move_id: Mapped[Optional[int]] = mapped_column(Integer)  # 关联维修返回入库单
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def status_label(self) -> str:
        return REPAIR_STATUS_LABELS.get(self.status, self.status)


class AssetScrap(Base):
    """报废单（申请 → 管理员审批 → 处置）。"""

    __tablename__ = "asset_scraps"
    __table_args__ = (Index("ix_asset_scraps_asset", "asset_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    reason: Mapped[str] = mapped_column(String(500), default="")  # 报废原因
    applied_by: Mapped[str] = mapped_column(String(40), default="")
    apply_date: Mapped[Optional[date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/approved/disposed/rejected
    before_status: Mapped[str] = mapped_column(String(20), default="")  # 申请前的资产状态，驳回时回滚
    approver: Mapped[str] = mapped_column(String(40), default="")
    approve_date: Mapped[Optional[date]] = mapped_column(Date)
    reject_reason: Mapped[str] = mapped_column(String(300), default="")
    disposal_method: Mapped[str] = mapped_column(String(100), default="")  # 处置方式
    disposal_date: Mapped[Optional[date]] = mapped_column(Date)
    move_id: Mapped[Optional[int]] = mapped_column(Integer)  # 关联报废出库单
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def status_label(self) -> str:
        return SCRAP_STATUS_LABELS.get(self.status, self.status)


class AssetFile(Base):
    """资产附件（发票、验收单、照片、维修单据）。"""

    __tablename__ = "asset_files"
    __table_args__ = (Index("ix_asset_files_asset", "asset_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")  # 相对 ARCHIVE_DIR
    ext: Mapped[str] = mapped_column(String(20), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str] = mapped_column(String(100), default="")
    checksum: Mapped[str] = mapped_column(String(64), default="")
    category: Mapped[str] = mapped_column(String(20), default="other")  # invoice/acceptance/photo/repair/other
    uploader: Mapped[str] = mapped_column(String(40), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


# ---------------------------------------------------------------- 供应商管理（2026-12-22）
# 口径：供应商档案 → 服务人员 → 一人一份保密协议 → 任务派生派单。
# 派单挂在院内任务下（dispatches.task_id），不改任务状态机；验收回写 TaskLog。

SUPPLIER_STATUS_LABELS = {
    "pending": "待准入",
    "active": "合作中",
    "suspended": "暂停合作",
    "disabled": "已停用",
}
STAFF_STATUS_LABELS = {"active": "在职", "disabled": "已停用"}
NDA_STATUS_LABELS = {
    "pending": "待签署",
    "valid": "有效",
    "void": "已作废",
}
DISPATCH_STATUS_LABELS = {
    "pending": "待接单",
    "accepted": "已接单",
    "working": "服务中",
    "accepting": "待验收",
    "done": "已验收",
    "void": "已作废",
}
DISPATCH_FLOW = ("pending", "accepted", "working", "accepting", "done")
DISPATCH_ACTION_LABELS = {
    "create": "生成派单",
    "accept": "登记接单",
    "start": "开始服务",
    "submit": "提交验收",
    "finish": "验收通过",
    "void": "作废派单",
    "edit": "修改派单",
}


def _as_date(value):
    """把 DATE 列可能返回的 date 或字符串统一成 date，空值返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


class Supplier(Base):
    """供应商档案。状态 = 准入/合作口径；资质到期单独预警，不混进状态里。"""

    __tablename__ = "suppliers"
    __table_args__ = (
        Index("ix_suppliers_status", "status"),
        Index("ix_suppliers_name", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    credit_code: Mapped[str] = mapped_column(String(50), default="")
    category: Mapped[str] = mapped_column(String(100), default="")
    contact: Mapped[str] = mapped_column(String(60), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    qualification_expiry: Mapped[Optional[date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def status_label(self) -> str:
        return SUPPLIER_STATUS_LABELS.get(self.status, self.status)

    @property
    def qual_state(self) -> str:
        """资质有效期状态：none / expired / soon / ok（30 天内算临期）。"""
        d = _as_date(self.qualification_expiry)
        if d is None:
            return "none"
        today = date.today()
        if d < today:
            return "expired"
        if d <= today + timedelta(days=30):
            return "soon"
        return "ok"


class SupplierFile(Base):
    """供应商资质附件（营业执照、资质证书、报价单等）。"""

    __tablename__ = "supplier_files"
    __table_args__ = (Index("ix_supplier_files_supplier", "supplier_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")
    ext: Mapped[str] = mapped_column(String(20), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str] = mapped_column(String(100), default="")
    checksum: Mapped[str] = mapped_column(String(64), default="")
    category: Mapped[str] = mapped_column(String(20), default="other")
    uploader: Mapped[str] = mapped_column(String(40), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class SupplierStaff(Base):
    """供应商派驻/上门服务人员。权限与保密协议都挂到这个人身上。"""

    __tablename__ = "supplier_staffs"
    __table_args__ = (Index("ix_supplier_staffs_supplier", "supplier_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(60), default="")
    role: Mapped[str] = mapped_column(String(60), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    entry_permit_expiry: Mapped[Optional[date]] = mapped_column(Date)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def status_label(self) -> str:
        return STAFF_STATUS_LABELS.get(self.status, self.status)


class SupplierNda(Base):
    """保密协议：一人一份 + 签章扫描件，到期按人预警。"""

    __tablename__ = "supplier_ndas"
    __table_args__ = (
        Index("ix_supplier_ndas_staff", "staff_id"),
        Index("ix_supplier_ndas_supplier", "supplier_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    staff_id: Mapped[int] = mapped_column(Integer, default=0)
    supplier_id: Mapped[int] = mapped_column(Integer, default=0)
    code: Mapped[str] = mapped_column(String(60), default="")
    signed_on: Mapped[Optional[date]] = mapped_column(Date)
    expires_on: Mapped[Optional[date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    name: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def state(self) -> str:
        """综合状态：pending / void / expired / soon / valid。"""
        if self.status in ("pending", "void"):
            return self.status
        d = _as_date(self.expires_on)
        if d is None:
            return "valid"
        today = date.today()
        if d < today:
            return "expired"
        if d <= today + timedelta(days=30):
            return "soon"
        return "valid"

    @property
    def state_label(self) -> str:
        return {
            "pending": "待签署",
            "void": "已作废",
            "expired": "已过期",
            "soon": "临期",
            "valid": "有效",
        }.get(self.state, self.state)

    @property
    def tone(self) -> str:
        return {
            "pending": "danger",
            "void": "muted",
            "expired": "danger",
            "soon": "warning",
            "valid": "success",
        }.get(self.state, "muted")


class Dispatch(Base):
    """派单：院内任务的对外执行层。一个任务可有多张派单（如分次外委）。"""

    __tablename__ = "dispatches"
    __table_args__ = (
        Index("ix_dispatches_task", "task_id"),
        Index("ix_dispatches_supplier", "supplier_id"),
        Index("ix_dispatches_status", "status"),
        UniqueConstraint("code", name="uq_dispatches_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), default="")
    task_id: Mapped[int] = mapped_column(Integer, default=0)
    supplier_id: Mapped[int] = mapped_column(Integer, default=0)
    staff_id: Mapped[int] = mapped_column(Integer, default=0)
    nda_id: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    assigned_by: Mapped[str] = mapped_column(String(40), default="")
    assigned_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    accept_note: Mapped[str] = mapped_column(String(300), default="")
    void_reason: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def status_label(self) -> str:
        return DISPATCH_STATUS_LABELS.get(self.status, self.status)

    @property
    def tone(self) -> str:
        return {
            "pending": "warning",
            "accepted": "info",
            "working": "info",
            "accepting": "teal",
            "done": "success",
            "void": "muted",
        }.get(self.status, "muted")


class DispatchLog(Base):
    """派单流转痕迹（接单、开工、验收、作废等）。"""

    __tablename__ = "dispatch_logs"
    __table_args__ = (Index("ix_dispatch_logs_dispatch", "dispatch_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_id: Mapped[int] = mapped_column(Integer, default=0)
    action: Mapped[str] = mapped_column(String(30), default="")
    operator: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def action_label(self) -> str:
        return DISPATCH_ACTION_LABELS.get(self.action, self.action)
