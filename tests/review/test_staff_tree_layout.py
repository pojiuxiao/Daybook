# -*- coding: utf-8 -*-
"""人员页「左科室树 + 右人员表」布局（2026-10-26 大杨要求，对齐医院 HIS 习惯）。

临时库，不碰正式 task.db。钉死这些行为：
  1. 左树列出全部科室（含停用的、含「未指定科室」），顺序跟科室表 sort 一致
  2. 点科室 = 过滤右表，且**别科室的人真的不出现**（不能只看"该出现的出现了"）
  3. `__none__` 筛出未指定科室的人
  4. kw 只作用于右表和树的计数，左树仍然是全貌
  5. sid 高亮对应行
  6. 「登录账号」列显示绑定的账号名，没绑的显示"未关联"
  7. 停用人员在树里带「停用」标记
"""
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import Department, Staff, User  # noqa: E402
from app.services import admin_service as adm  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wb_tree_test_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / "t.db"
adm.ARCHIVE_DIR = TMP / "archive"
dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

results = []


def check(name, ok, extra=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"))


# ---------------------------------------------------------------- 基础数据
db = dbmod.SessionLocal()
db.add(User(username="boss", display_name="管理员", password_hash=hash_password("pw123456"),
            role="admin", active=True))
db.add_all([
    Department(name="信息科", sort=1, active=True),
    Department(name="医保办", sort=2, active=True),
    Department(name="已撤并科室", sort=3, active=False),
    Department(name="空科室", sort=4, active=True),
])
db.commit()

s_zhang = Staff(name="张三", dept="信息科", role="handler", phone="13900000001", active=True)
s_li = Staff(name="李四", dept="信息科", role="handler", active=False)
s_wang = Staff(name="王五", dept="医保办", role="handler", active=True)
s_zhao = Staff(name="赵六", dept="已撤并科室", role="handler", active=True)
s_free = Staff(name="孙七", dept="", role="handler", active=True)
db.add_all([s_zhang, s_li, s_wang, s_zhao, s_free])
db.commit()

# 账号绑定：张三绑一个，其他人不绑
db.add(User(username="zhangsan", display_name="张三", password_hash=hash_password("pw123456"),
            role="user", active=True, staff_id=s_zhang.id))
db.commit()

ids = {s.name: s.id for s in (s_zhang, s_li, s_wang, s_zhao, s_free)}
db.close()

c = TestClient(main_mod.app)
r = c.post("/login", data={"username": "boss", "password": "pw123456"}, follow_redirects=False)
check("登录成功", r.status_code in (302, 303), r.status_code)


def page(url):
    resp = c.get(url)
    assert resp.status_code == 200, f"{url} -> {resp.status_code}"
    return resp.text


def in_table(html, name):
    """右表里有没有这个人（用行 id 判断，避免把别处的人名当命中）。"""
    return f'id="row-{ids[name]}"' in html


def tree_block(html):
    i = html.find('<aside class="dept-tree')
    return html[i:html.find("</aside>", i)]


def in_tree(html, text):
    """左栏里有没有这段文字。左栏**只该有科室名**，不该有人名。"""
    return text in tree_block(html)


# ---------------------------------------------------------------- 1. 左栏全貌
html = page("/admin/staffs")
check("页面标题是人员与科室", "人员与科室" in html)
check("左栏容器在", 'class="dept-tree' in html)
check("左栏含启用科室 信息科", in_tree(html, "信息科"))
check("左栏含停用科室 已撤并科室", in_tree(html, "已撤并科室"))
check("左栏含 未指定科室", in_tree(html, "未指定科室"))
check("左栏含没有人、也没被筛掉的科室", in_tree(html, "dept=" + quote("空科室")))
# 这条是大杨 17:21 明确要求的：左栏只要科室，人名全部留在右表
check("左栏不出现任何人名", all(not in_tree(html, n) for n in ids),
      [n for n in ids if in_tree(html, n)])
check("左栏一行一个科室（5 组 + 全部人员）", tree_block(html).count('class="tree-row') == 6,
      tree_block(html).count('class="tree-row'))
check("左栏不再有可展开的下钻节点", "<details" not in tree_block(html))
check("停用科室在左栏带标记", "已撤并科室<em class=\"leaf-off\">停用</em>" in tree_block(html))
# 顺序按 sort：信息科 < 医保办 < 已撤并
i_info, i_yb, i_off = (tree_block(html).find("dept=" + quote(n)) for n in ("信息科", "医保办", "已撤并科室"))
check("左栏按科室排序（信息科在医保办前）", 0 < i_info < i_yb, f"{i_info},{i_yb}")
check("未指定科室排最后", tree_block(html).rfind("dept=__none__") > i_off, f"{i_off}")
check("全量右表 5 人", len([n for n in ids if in_table(html, n)]) == 5)

# ---------------------------------------------------------------- 2. 按科室过滤
html = page("/admin/staffs?dept=" + quote("信息科"))
check("信息科过滤：张三在", in_table(html, "张三"))
check("信息科过滤：李四在（停用也显示）", in_table(html, "李四"))
check("信息科过滤：王五不在", not in_table(html, "王五"))
check("信息科过滤：孙七（未指定）不在", not in_table(html, "孙七"))
check("信息科过滤：标题变成科室名", "信息科\n" in html or ">信息科" in html)
check("过滤时左栏仍是全貌（医保办链接还在）", in_tree(html, "dept=" + quote("医保办")))
check("过滤时选中科室带 on 类", 'class="tree-row on' in html)
check("过滤时计数显示 2 人", "2 人" in html)

# ---------------------------------------------------------------- 3. 未指定科室
html = page("/admin/staffs?dept=__none__")
check("__none__：孙七在", in_table(html, "孙七"))
check("__none__：张三不在", not in_table(html, "张三"))

# ---------------------------------------------------------------- 4. 搜索
html = page("/admin/staffs?kw=" + quote("王五"))
check("搜王五：王五在", in_table(html, "王五"))
check("搜王五：张三不在右表", not in_table(html, "张三"))
check("搜王五：左栏只留有匹配人的科室", in_tree(html, "dept=" + quote("医保办"))
      and not in_tree(html, "dept=" + quote("信息科")))
check("搜王五：不显示 0 人的科室", not in_tree(html, "dept=" + quote("空科室")))
check("搜王五：左栏仍然没有人名", all(not in_tree(html, n) for n in ids))
check("搜索框记住关键词", 'value="王五"' in html)

html = page("/admin/staffs?kw=" + quote("13900000001"))
check("按电话能搜到张三", in_table(html, "张三"))

html = page("/admin/staffs?kw=" + quote("查无此人"))
check("搜不到时给空态文案", "没有匹配" in html)

# 搜索 + 科室叠加
html = page("/admin/staffs?kw=" + quote("张") + "&dept=" + quote("医保办"))
check("科室+搜索叠加：张三被科室排除", not in_table(html, "张三"))

# ---------------------------------------------------------------- 5. 高亮
html = page(f"/admin/staffs?dept={quote('信息科')}&sid={ids['李四']}")
check("sid 高亮对应行", f'id="row-{ids["李四"]}"' in html and 'row-sel"' in html)
html = page("/admin/staffs")
check("未选时不出现 row-sel", 'row-sel"' not in html)

# ---------------------------------------------------------------- 6. 登录账号列
html = page("/admin/staffs")
check("张三显示关联账号 zhangsan", "zhangsan" in html)
check("未绑定的显示未关联", "未关联" in html)
check("表头有登录账号列", "登录账号" in html)
check("表头有 8 列", html.count("<th ") >= 8, html.count("<th "))

# ---------------------------------------------------------------- 7. 停用标记
check("树里停用人带「停用」小标", "leaf-off" in html)
check("停用行有 row-off 样式", "row-off" in html)

# ---------------------------------------------------------------- 8. 科室标签不受影响
html = page("/admin/staffs?tab=depts")
check("科室标签仍可用", "科室列表" in html)
check("科室标签下不渲染人员树", 'class="dept-tree' not in html)

# ---------------------------------------------------------------- 9. 兼容旧链接
html = page("/admin/staffs?dept=" + quote("医保办"))
check("旧式 dept 链接照样过滤", in_table(html, "王五") and not in_table(html, "张三"))

# ---------------------------------------------------------------- 汇总
bad = [n for n, ok in results if not ok]
print("\n%d/%d 通过" % (len(results) - len(bad), len(results)))
if bad:
    print("失败：" + "、".join(bad))
    sys.exit(1)
