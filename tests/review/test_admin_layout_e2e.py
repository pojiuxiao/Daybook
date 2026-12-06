# -*- coding: utf-8 -*-
"""后台各管理页「列表靠左 / 新增靠右 / 紧凑」结构断言（临时库，不碰正式 task.db）。"""
import sys, tempfile
from pathlib import Path

sys.path.insert(0, '.')
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod, app.main as main_mod
from app.auth import hash_password
from app.models import User, Department, Staff, DictItem
from fastapi.testclient import TestClient
from app.services import admin_service as adm

TMP = Path(tempfile.mkdtemp(prefix='wb_admlayout_'))
engine = create_engine('sqlite:///' + (TMP / 't.db').as_posix(),
                       connect_args={'check_same_thread': False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / 't.db'
adm.ARCHIVE_DIR = TMP / 'archive'
dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

s = dbmod.SessionLocal()
s.add(User(username='rev', display_name='审查', password_hash=hash_password('rev123'),
           role='admin', active=True))
s.add(Department(name='信息科', sort=1, active=True))
s.add(Staff(name='测试员', dept='信息科', role='经办', active=True))
s.commit()
s.close()

c = TestClient(main_mod.app)
c.post('/login', data={'username': 'rev', 'password': 'rev123', 'next': ''})

# 页面 -> (新增表单 action, 新增卡标题, 是否用单行 inline-add)
# 注：/admin/staffs 2026-10-26 改成「左科室树 + 右人员表」，不再是 two-col 左右分区，
#     单独在后面断言，见「人员页新布局」一段。
PAGES = [
    ('/admin/depts', '/admin/depts/create', '新增科室', True),
    ('/admin/dicts', '/admin/dicts/create', '新增到', False),
    ('/admin/types', '/admin/types/create', '新增类型', True),
    ('/admin/users', '/admin/users/create', '新增用户', False),
]

results = []
for path, action, title, inline in PAGES:
    r = c.get(path)
    html = r.text
    checks = {}
    checks['页面 200'] = r.status_code == 200
    checks['套用 adm-page 容器'] = 'class="adm-page"' in html
    checks['引用了通用紧凑样式'] = '.adm-page .card {' in html
    checks['左右分区 .two-col'] = 'class="two-col"' in html
    i_main = html.find('class="col-main"')
    i_side = html.find('class="col-side"')
    checks['列表在主区（左）'] = 0 <= i_main < i_side
    checks['新增表单在副栏（右）'] = i_side > 0 and 0 <= i_side < html.find(action)
    checks[f'新增卡标题「{title}」'] = title in html
    checks['新增表单 action 正确'] = f'action="{action}"' in html
    if inline:
        seg = html[html.find('class="inline-add"'):]
        checks['输入框与按钮同行（inline-add）'] = 'class="inline-add"' in html and '</div>' in seg
        checks['旧的 min-width:240px 折行元凶已去掉'] = 'min-width:240px' not in html
    checks['没有残留 btn-row 通栏新增'] = f'action="{action}" class="btn-row"' not in html
    results.append((path, checks))

# 各页保留的关键元素（防误删）
r_d = c.get('/admin/depts')
r_s = c.get('/admin/staffs')
r_x = c.get('/admin/dicts')
r_t = c.get('/admin/types')
r_u = c.get('/admin/users')

# 人员页新布局（2026-10-26）：左栏只列科室（不铺人名）+ 右人员表，新增表单折叠在主区顶部
_s = r_s.text
results.append(('/admin/staffs 新布局', {
    '左栏 + 右表两栏': 'class="staff-layout"' in _s and 'class="dept-tree' in _s,
    '左栏在表格前面': 0 <= _s.find('class="dept-tree') < _s.find('<table class="grid'),
    '左栏只列科室、不出现人名': 'class="tree-row' in _s and 'class="tree-leaf' not in _s,
    '不再用 two-col 副栏': 'class="col-side"' not in _s,
    '新增表单折叠在右表上方': 'class="add-box' in _s
        and _s.find('class="add-box') < _s.find('action="/admin/staffs/create"'),
    '新增表单 action 正确': 'action="/admin/staffs/create"' in _s,
    '新增人员标题在': '新增人员' in _s,
    '有搜索框': 'name="kw"' in _s,
    '有登录账号列': '登录账号' in _s,
    # 2026-12-05：人员表改「查看 / 编辑」两态，不再一进页面就是满屏输入框
    '姓名列为查看态文字': 'class="cell-text"' in _s,
    '行内编辑入口存在': 'data-row-edit="staff-' in _s and 'data-edit' in _s,
    '查看态保留编辑按钮、保存按钮默认隐藏': 'btn-edit' in _s and 'btn-save' in _s,
}))
# 字典页改成「点行选中 → 右栏编辑」：「同步历史」只在选中后的编辑面板里，
# 所以要带 ?sel= 再取一次页面。
_s2 = dbmod.SessionLocal()
_first_dict = _s2.query(DictItem).order_by(DictItem.id).first()
_s2.close()
r_xs = c.get(f'/admin/dicts?sel={_first_dict.id}') if _first_dict else r_x
keep = {
    '科室页：同步历史 + 启停': 'name="sync_history"' in r_d.text and '/toggle' in r_d.text,
    '人员页：左科室树 + 同步历史': 'class="dept-tree' in r_s.text and 'name="sync_history"' in r_s.text,
    '字典页：固定码说明': '这些为什么不让改' in r_x.text and '状态机封闭流转' in r_x.text,
    '字典页：新增表单带设为默认': 'name="is_default"' in r_x.text,
    '字典页：选中后编辑面板带同步历史': 'name="sync_history"' in r_xs.text,
    '字典页：点行选中 + 右栏编辑': 'class="pick-row' in r_x.text and '/update' in r_xs.text,
    '字典页：表格不再有逐行操作列': '>操作</th>' not in r_x.text,
    '类型页：排步骤入口 + 模块说明': '排步骤' in r_t.text and '这个模块怎么用' in r_t.text,
    '用户页：关联人员下拉 + 编辑授权': 'name="staff_id"' in r_u.text and '编辑 / 授权' in r_u.text,
}
results.append(('保留项', keep))

# 操作日志：筛选栏必须一行排开（三个下拉 + 查询按钮 + 计数），不能各自占满一行
r_o = c.get('/admin/oplogs')
oh = r_o.text
i_form = oh.find('action="/admin/oplogs"')
seg = oh[i_form:oh.find('</form>', i_form)] if i_form > 0 else ''
oplogs = {
    '日志页 200': r_o.status_code == 200,
    '筛选栏用 filter-bar（flex 一行）': 'class="filter-bar"' in oh,
    '旧的 form-inline 已弃用（CSS 里没有这个类）': 'form-inline' not in oh,
    '三个下拉都 width:auto': seg.count('width:auto') == 3,
    '下拉宽度已收窄（max-width）': seg.count('max-width') == 3,
    '查询按钮排在所有下拉之后': seg.find('type="submit"') > seg.rfind('<select') >= 0,
    '计数提示排在按钮之后': seg.find('本页') > seg.find('type="submit"') >= 0,
}
results.append(('操作日志筛选栏', oplogs))

total = bad = 0
for name, checks in results:
    fails = [k for k, v in checks.items() if not v]
    total += len(checks)
    bad += len(fails)
    print(f'--- {name} ---')
    for k, v in checks.items():
        print(('PASS ' if v else 'FAIL ') + k)

print(f'\n合计 {total-bad}/{total} 通过' + ('' if not bad else f'，失败 {bad} 项'))
sys.exit(1 if bad else 0)
