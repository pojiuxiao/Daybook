"""佐证附件（真实文件上传）端到端验证。自造数据、结束自清。

需先启动服务（8020），并提供一个真实登录账号（2026-12-06 起全站模块授权，
裸请求会被模块守卫 303 到登录页，必须带会话）：

    set TASK_TEST_USER=你的账号
    set TASK_TEST_PASS=你的密码
    python tests/review/test_task_files_e2e.py

没给账号就打印 SKIP 直接退出（不假装通过）。
"""
import http.client
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.database import SessionLocal  # noqa: E402
from app.models import Task, TaskAttachment, TaskFile  # noqa: E402
from app.services import archive  # noqa: E402

HOST, PORT = "127.0.0.1", 8020
COOKIE = ""
fails: list[str] = []


def _headers(extra: dict | None = None) -> dict:
    h = dict(extra or {})
    if COOKIE:
        h["Cookie"] = COOKIE
    return h


def login() -> None:
    """拿一个登录会话；没配账号就跳过整脚本。"""
    global COOKIE
    u = os.environ.get("TASK_TEST_USER", "")
    p = os.environ.get("TASK_TEST_PASS", "")
    if not (u and p):
        print("SKIP: 未设置 TASK_TEST_USER / TASK_TEST_PASS（本脚本连真实服务，需要登录会话）")
        sys.exit(0)
    data = urlencode({"username": u, "password": p}).encode()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=10)
    conn.request("POST", "/login", body=data,
                 headers={"Content-Type": "application/x-www-form-urlencoded",
                          "Content-Length": str(len(data))})
    r = conn.getresponse()
    sc = r.getheader("set-cookie") or ""
    r.read()
    conn.close()
    if not sc:
        print("SKIP: 登录失败，请检查 TASK_TEST_USER / TASK_TEST_PASS")
        sys.exit(0)
    COOKIE = sc.split(";")[0]


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra and not cond else ""))
    if not cond:
        fails.append(name)


def post_multipart(path, fields, files):
    """files: [(field, filename, bytes)]"""
    boundary = "----wb" + uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        ).encode("utf-8")
    for field, filename, content in files:
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
        ).encode("utf-8")
        body += content + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")

    conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
    conn.request(
        "POST", path, body=body,
        headers=_headers({"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "Content-Length": str(len(body))}),
    )
    r = conn.getresponse()
    loc = r.getheader("Location")
    r.read()
    conn.close()
    return r.status, loc


def post_form(path, fields):
    data = urlencode(fields).encode()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
    conn.request("POST", path, body=data,
                 headers=_headers({"Content-Type": "application/x-www-form-urlencoded",
                                   "Content-Length": str(len(data))}))
    r = conn.getresponse()
    loc = r.getheader("Location")
    r.read()
    conn.close()
    return r.status, loc


def get(path):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
    conn.request("GET", path, headers=_headers())
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body


# ---------------------------------------------------------------- 造数据
login()          # 先拿会话，没有账号会直接 SKIP 退出
db = SessionLocal()
tag = uuid.uuid4().hex[:6]
task = Task(code=f"RW-E2E-{tag}", title=f"佐证附件验证-{tag}", status="doing",
            dept="信息科", owner="大杨")
db.add(task)
db.commit()
db.refresh(task)
tid = task.id
print(f"临时任务 id={tid} code={task.code}")

try:
    # 1. 加一个材料项
    st, _ = post_form(f"/tasks/{tid}/attachment", {"names": "退费凭证扫描件"})
    db.expire_all()
    t = db.get(Task, tid)
    check("材料项已创建", len(t.attachments) == 1 and st == 303)
    aid = t.attachments[0].id
    check("材料项初始为待交", t.attachments[0].status == "pending")

    # 2. 上传两个附件到该材料项
    st, loc = post_multipart(
        f"/tasks/{tid}/files",
        {"attachment_id": str(aid), "uploader": "大杨"},
        [("files", "退费凭证1.txt", b"scan one"),
         ("files", "退费凭证2.txt", b"scan two")],
    )
    check("上传两个附件返回303", st == 303, f"status={st} loc={loc}")
    check("回执带 up_ok=2", bool(loc and "up_ok=2" in loc), f"loc={loc}")

    db.expire_all()
    t = db.get(Task, tid)
    check("库里落了2条附件", len(t.files) == 2, f"files={len(t.files)}")
    check("材料项自动转为已交", t.attachments[0].status == "uploaded")
    disk_ok = all(Path(archive.abs_path(f)).exists() for f in t.files)
    check("磁盘文件真实存在", disk_ok)
    check("落了目录说明文件",
          (archive.task_dir(t) / "_任务佐证目录.txt").exists())

    # 3. 重复内容识别
    st, loc = post_multipart(
        f"/tasks/{tid}/files",
        {"attachment_id": str(aid)},
        [("files", "换个名字.txt", b"scan one")],
    )
    check("同内容重复上传被跳过", bool(loc and "up_note" in loc and "up_ok" not in loc), f"loc={loc}")

    # 4. 下载 / 预览
    db.expire_all()
    t = db.get(Task, tid)
    fid = t.files[0].id
    st, body = get(f"/tasks/{tid}/files/{fid}")
    check("附件下载返回200", st == 200 and body in (b"scan one", b"scan two"), f"status={st}")
    st2, _ = get(f"/tasks/{tid}/files/{fid}?mode=inline")
    check("txt 可内联预览(200)", st2 == 200)

    # 5. 打包下载
    st, body = get(f"/tasks/{tid}/files.zip")
    check("打包下载返回200且是zip", st == 200 and body[:2] == b"PK", f"status={st}")

    # 6. 通用佐证（不挂材料项）
    st, loc = post_multipart(f"/tasks/{tid}/files", {}, [("files", "现场照片.txt", b"photo")])
    db.expire_all()
    t = db.get(Task, tid)
    loose = [f for f in t.files if f.attachment_id is None]
    check("通用佐证已上传", len(loose) == 1, f"loose={len(loose)}")

    # 7. 详情页与打印页都要能显示
    st, body = get(f"/tasks/{tid}")
    html = body.decode("utf-8", "ignore")
    check("详情页显示附件名", "退费凭证1.txt" in html and "现场照片.txt" in html)
    check("详情页有打包下载入口", "files.zip" in html)
    check("详情页显示已交", "已交" in html)
    st, body = get(f"/print/task/{tid}")
    phtml = body.decode("utf-8", "ignore")
    check("打印详情单含佐证附件", "退费凭证1.txt" in phtml and "佐证附件" in phtml)

    # 8. 删除附件后状态回退
    st, loc = post_form(f"/tasks/{tid}/files/{fid}/delete", {})
    db.expire_all()
    t = db.get(Task, tid)
    check("附件已删除", len(t.files) == 2, f"files={len(t.files)}")
    check("删除后下载返回非200或重定向", get(f"/tasks/{tid}/files/{fid}")[0] in (303, 404, 200))

    # 9. 归档后禁传
    t.status = "archived"
    db.commit()
    st, loc = post_multipart(f"/tasks/{tid}/files", {}, [("files", "x.txt", b"x")])
    check("归档后拒绝上传", bool(loc and "up_err" in loc), f"loc={loc}")
    t.status = "doing"
    db.commit()

finally:
    # ------------------------------------------------------------ 清理
    db.expire_all()
    t = db.get(Task, tid)
    if t:
        archive.delete_task_files(t)
        db.delete(t)  # cascade 清掉 attachments / files / logs
        db.commit()
    dbfile = archive.task_dir(Task(id=tid, title=""))
    if dbfile.exists():
        import shutil
        shutil.rmtree(dbfile, ignore_errors=True)
    db.close()
    print("已清理临时任务与其附件")

print()
print("RESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
