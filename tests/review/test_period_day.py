"""验证「每日」重复周期类型：周期计算 + 实例生成（临时库，不碰真实数据）。"""
import sys, tempfile
from pathlib import Path

ROOT = Path("D:/workspace/workbuddy/任务管理系统")
sys.path.insert(0, str(ROOT))

from datetime import date, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import app.database as dbmod
import app.models as models
import app.services.task_service as svc

TMP = Path(tempfile.mkdtemp(prefix="period_day_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(),
                       connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
dbmod.SessionLocal = TestSession

PASS, FAIL = [], []
def check(name, ok):
    (PASS if ok else FAIL).append(name)
    print(("PASS " if ok else "FAIL ") + name)

# ---- 1. 周期计算函数 ----
today = date(2026, 10, 19)
check("period_key(day) = iso日期", svc.period_key("day", today) == "2026-10-19")
check("period_start(day) = 当天", svc.period_start("day", today) == today)
check("next_period_start(day) = +1天", svc.next_period_start("day", today) == today + timedelta(days=1))
check("period_key 与其它类型不冲突", svc.period_key("month", today) == "2026-10")

# ---- 2. 实例生成：start_date 为 3 天前，应补出 4 期（含今天）----
db = TestSession()
db.add(models.TaskDef(
    name="每日巡检",
    period="day",
    gen_day=99,            # 每日应忽略 gen_day
    duration_days=1,
    start_date=today - timedelta(days=3),
    active=True,
))
db.commit()

created = svc.materialize_due_tasks(db, today)
check("每日生成数量 = (today-start)+1 = 4", len(created) == 4)
labels = sorted(t.period_label for t in created)
check("期次为连续日期 iso", labels == [
    "2026-10-16", "2026-10-17", "2026-10-18", "2026-10-19"])
check("标题含期次", all(lbl in t.title for t, lbl in zip(created, labels)))
check("due_date = 生成日 + duration", created[0].due_date == date(2026, 10, 16) + timedelta(days=1))

# ---- 3. 幂等：再跑一次不应重复生成 ----
created2 = svc.materialize_due_tasks(db, today)
check("再次生成数量为 0（幂等）", len(created2) == 0)

# ---- 4. 未来 start_date 不生成 ----
db.add(models.TaskDef(name="未来每日", period="day", gen_day=1,
                      start_date=today + timedelta(days=1), active=True))
db.commit()
created3 = svc.materialize_due_tasks(db, today)
check("start_date 在未来不生成", len(created3) == 0)

# ---- 5. 跳过某期 ----
db.add(models.TaskDef(name="带跳过", period="day", gen_day=1,
                      start_date=today - timedelta(days=2),
                      skip_periods="2026-10-18", active=True))
db.commit()
created4 = svc.materialize_due_tasks(db, today)
check("跳过指定期次（2天应得1，跳过1 => 2条）", len(created4) == 2)

db.close()
print(f"\n汇总：通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    print("失败项：", FAIL)
    sys.exit(1)
