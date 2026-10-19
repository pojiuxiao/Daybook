"""审查用临时验证：佐证材料空提交不再返回 422 裸 JSON。用完即删。

不依赖 8020 服务、不碰正式库 —— 临时 SQLite + TestClient 进程内验证。
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

tmpdir = tempfile.mkdtemp(prefix="wb_review_")

# 在导入 app.database 前替换库路径 —— database.py 目前不支持环境变量，直接改模块属性
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
import app.database as database
import app.models as models  # noqa: F401 注册模型

engine = create_engine(
    "sqlite:///" + Path(tmpdir, "review.db").as_posix(),
    connect_args={"check_same_thread": False},
    future=True,
)
Base.metadata.create_all(engine)
TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

database.engine = engine
database.SessionLocal = TestSession
database.DB_PATH = Path(tmpdir, "review.db")
database.DB_URL = "sqlite:///" + Path(tmpdir, "review.db").as_posix()

# 全站登录后，中间件直接用 app.main.SessionLocal（真实库），需一并切到临时库
import app.main as main_mod  # noqa: E402

main_mod.SessionLocal = TestSession

# 种子：一条任务
db = TestSession()
t = models.Task(code="RW-TEST-0001", title="验证任务", status="doing")
db.add(t)
db.commit()
db.refresh(t)
tid = t.id
db.close()

from fastapi.testclient import TestClient

from app.main import app

def _override_db():
    db = TestSession()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = _override_db
client = TestClient(app)

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# 全站登录：建管理员并登录（临时库）
from app.auth import hash_password
from app.models import User as _User

_s = TestSession()
if _s.query(_User).count() == 0:
    _s.add(_User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True))
    _s.commit()
_s.close()
client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)

# 1. 空 body 提交（复现截图场景）→ 应 303 重定向，不再 422
r = client.post(f"/tasks/{tid}/attachment", content=b"", follow_redirects=False)
check("空body提交返回303(非422)", r.status_code == 303)
check("空body重定向带err提示", "err=" in r.headers.get("location", ""))

# 2. 只填空白行 → 同样友好处理
r2 = client.post(f"/tasks/{tid}/attachment", data={"names": "\n \n"}, follow_redirects=False)
check("纯空白行提交返回303", r2.status_code == 303 and "err=" in r2.headers.get("location", ""))

# 3. 正常提交 → 303 且材料落库
r3 = client.post(f"/tasks/{tid}/attachment", data={"names": "退费凭证\n自查报告"}, follow_redirects=False)
check("正常提交返回303", r3.status_code == 303)
db = TestSession()
rows = db.query(models.TaskAttachment).filter(models.TaskAttachment.task_id == tid).all()
check("两条材料已落库", sorted(a.name for a in rows) == ["自查报告", "退费凭证"])
check("材料状态为待交", all(a.status == "pending" for a in rows))
db.close()

print()
print("RESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
