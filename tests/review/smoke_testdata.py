# -*- coding: utf-8 -*-
"""正式库重建后的真实 HTTP 冒烟验证（只读抓取，不改数据）。"""
import os, time, urllib.request, urllib.parse, urllib.error, http.cookiejar
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
BASE = "http://127.0.0.1:8020"

for _ in range(20):
    try:
        r = urllib.request.urlopen(BASE + "/healthz", timeout=2)
        print("healthz", r.status, r.read().decode()[:55])
        break
    except Exception:
        time.sleep(1)
else:
    print("DOWN"); raise SystemExit(1)


def login(user, pw):
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    urllib.request.install_opener(op)
    d = urllib.parse.urlencode({"username": user, "password": pw}).encode()
    try:
        resp = urllib.request.urlopen(urllib.request.Request(BASE + "/login", data=d, method="POST"), timeout=5)
        return op, resp.geturl()
    except urllib.error.HTTPError as e:
        return op, "HTTPError " + str(e.code)


def fetch(url):
    try:
        r = urllib.request.urlopen(BASE + url, timeout=8)
        return r.status, r.read().decode("utf-8", "ignore"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", "HTTPError " + str(e.code)

# 登录 admin
op, url = login("admin", "admin123")
print("admin login ->", url.split("?")[-1][:30] or "/")

# 首页 / 台账
for u in ["/", "/tasks", "/docs", "/staffs" if False else "/admin/staffs", "/print/center?mode=all&year=2026"]:
    st, body, fin = fetch(u)
    print(f"{u:42s} -> {st} bytes={len(body)}")

# 打印汇总模式
st, body, _ = fetch("/print/center?mode=summary&year=2026")
print("summary center ->", st, "| 科室小计 x", body.count("科室小计"), "| 总计", "总计" in body)

# 打印稿
st, body, _ = fetch("/print/summary?year=2026")
print("print summary ->", st, "bytes=", len(body))

# Excel 导出
st, body, _ = fetch("/export/summary.xlsx?year=2026")
print("export xlsx ->", st, "bytes=", len(body))

# 普通用户 user01 登录 + 可见性
op2, url2 = login("user01", "test123")
print("user01 login ->", url2.split("?")[-1][:30] or "/")
st, body, _ = fetch("/tasks?year=2026")
print("user01 /tasks ->", st, "| 含科室6任务(应少)", body.count("科室6"))

# 拒收任务详情页（找一个 rejected）
import sqlite3
con = sqlite3.connect("data/task.db"); con.execute("PRAGMA query_only=1")
rid = con.execute("SELECT id FROM tasks WHERE status='rejected' LIMIT 1").fetchone()[0]
con.close()
st, body, _ = fetch(f"/tasks/{rid}")
print(f"rejected task {rid} detail ->", st, "| 已退回", "已退回" in body, "| 重新提交", "重新提交" in body)
