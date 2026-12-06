# -*- coding: utf-8 -*-
"""科室管理页左右分区改版：结构断言（临时库，不碰正式 task.db）。"""
import sys, tempfile
from pathlib import Path

sys.path.insert(0, '.')
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod, app.main as main_mod
from app.auth import hash_password
from app.models import User, Department
from fastapi.testclient import TestClient
from app.services import admin_service as adm
from app.services import perm_service

TMP = Path(tempfile.mkdtemp(prefix='wb_depts_test_'))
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
s.add_all([Department(name='信息科', sort=1, active=True),
           Department(name='已撤并科', sort=2, active=False)])
s.commit()
s.close()

c = TestClient(main_mod.app)
c.post('/login', data={'username': 'rev', 'password': 'rev123', 'next': ''})
# 2026-10-26：科室页已并入人员管理（第二个标签），主地址改为 /admin/staffs?tab=depts
r = c.get('/admin/staffs?tab=depts')
html = r.text

checks = {
    '页面 200': r.status_code == 200,
    '左右分区容器 .two-col': 'class="two-col"' in html,
    '列表在主区（左）': 'class="col-main"' in html,
    '新增在副栏（右）': 'class="col-side"' in html,
    '列表卡片在新增卡片之前': html.find('<h2>科室列表</h2>') < html.find('<h2>新增科室</h2>'),
    '新增表单用同行布局 .inline-add': 'class="inline-add"' in html,
    '不再用 btn-row 换行布局': 'action="/admin/depts/create" class="btn-row"' not in html,
    '输入框无 min-width:240px（旧换行元凶）': 'min-width:240px' not in html,
    '新增按钮仍在表单内': '<button class="btn primary small" type="submit">新增</button>' in html,
    '紧凑样式块存在': '.adm-page table.grid th' in html,
    '右栏窄屏可竖排（媒体查询）': '@media (max-width: 1100px)' in html,
    '编辑表单 id 保留': 'id="dept-' in html,
    '同步历史复选框保留': 'name="sync_history"' in html,
    '停用/启用按钮保留': '/toggle' in html,
    '删除确认保留': 'onsubmit="return confirm(' in html,
    # 2026-12-05：发文授权列从科室面板撤掉（统一走「模块授权」页），改成点「编辑」才可改
    '科室页不再有发文授权列': '发文授权' not in html and 'name="can_issue"' not in html,
    '科室名称为查看态文字': 'class="cell-text"' in html,
    '行内编辑入口存在': 'data-row-edit="dept-' in html and 'data-edit' in html,
    '查看态没有保存按钮': 'btn-save' in html,
    # 空表分支渲染不出来（本用例有数据），直接查模板源
    '空态提示改指右侧': '先在右侧新增一个' in Path('templates/admin/_depts_panel.html').read_text(encoding='utf-8'),
    '标签条存在': 'class="tab-bar' in html,
    '科室标签高亮': 'tab on' in html and 'tab=depts' in html,
}

# 两个科室都渲染出来
for nm in ('信息科', '已撤并科'):
    checks[f'科室「{nm}」渲染'] = nm in html
checks['停用科室有灰底'] = 'style="background:var(--surface-2);"' in html
checks['已停用标签渲染'] = '已停用' in html
checks['启用标签渲染'] = '>启用<' in html

# 2026-12-05：保存科室只改名/同步历史，**不能再顺手改模块授权**（旧版会按 can_issue 把 issued 关掉）
_s = dbmod.SessionLocal()
_dept = _s.query(Department).filter(Department.name == '信息科').first()
perm_service.set_dept_modules(_s, '信息科', {'issued', 'assets'})
_s.commit()
_s.close()
r_u = c.post(f'/admin/depts/{_dept.id}/update', data={'name': '信息科', 'sync_history': ''},
             follow_redirects=False)
checks['保存科室 303'] = r_u.status_code == 303
_s = dbmod.SessionLocal()
_granted = set(perm_service.dept_granted(_s, '信息科'))
_s.close()
checks['保存科室不动模块授权'] = _granted == {'issued', 'assets'}

# 老地址保留为跳转，旧书签不失效
r2 = c.get('/admin/depts', follow_redirects=False)
checks['老地址 /admin/depts → 303'] = r2.status_code == 303
checks['跳转到人员与科室页的科室标签'] = '/admin/staffs?tab=depts' in r2.headers.get('location', '')
# 跟随后内容一致
checks['跳转后仍是科室面板'] = '科室列表' in c.get('/admin/depts').text

bad = [k for k, v in checks.items() if not v]
for k, v in checks.items():
    print(('PASS ' if v else 'FAIL ') + k)
print(f'\n合计 {len(checks)-len(bad)}/{len(checks)} 通过' + ('' if not bad else f'，失败：{bad}'))
sys.exit(1 if bad else 0)
