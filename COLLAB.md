# 协作章程（两个 AI 会话并行开发同一项目时遵守）

> **背景**：本项目由两个会话并行开发，曾发生文件互相覆盖、端口反复启停、测试数据写进正式库的问题。
> 本文件是双方唯一的协作契约。**开工前先读本文件；改代码前先看自己的领地。**
>
> 维护者：`灵北星`（审查/基建）　+　`功能开发`（业务功能）
> 修改本文件：只允许用 Edit 追加自己的行，**禁止 Write 整体覆盖**。

---

## 一、角色与领地

一句话：**功能开发写功能，灵北星查问题、修基建、做验证。** 两人不碰对方的文件。

### 领地划分（按文件后缀与目录，机械可判）

| 领地 | 归属 | 具体 |
|---|---|---|
| `app/**/*.py` | **功能开发** | models / routers / services / config / database / main / seed / templating |
| `templates/**` | **功能开发** | 所有 Jinja2 页面与打印模板 |
| `static/**` | **功能开发** | css / js |
| `data/**` | **功能开发** | 正式库 `task.db` 与 `archive/` 档案 |
| `tests/**`（除 `tests/review/`） | **功能开发** | 功能自测脚本 |
| `app/routers/admin.py`、`app/services/admin_service.py`、`templates/admin/**` | **灵北星**（大杨指派） | 后台管理模块，2026-10-14 起由灵北星负责维护 |
| `*.bat` | **灵北星** | run / run_dev / setup / init_db |
| `deploy/**` | **灵北星** | 部署套件（安装脚本、环境检查、依赖清单、部署手册），2026-10-16 新增 |
| `README.md` | **灵北星** | 对外说明（功能文档由功能开发提供要点，灵北星统一落笔） |
| `COLLAB.md`、`collab/**` | **共享（只追加）** | 章程、台账、申请 |
| `tests/review/**` | **灵北星** | 审查用临时脚本 |
| `reviews/**` | **灵北星** | 审查报告（只读审查，不改功能代码） |

### 灵北星不改功能代码

审查发现的问题**写进 `collab/CHANGELOG.md` 的问题区**，由功能开发修。
**唯一例外——紧急故障**：服务起不来、页面 500、数据可能损坏时，灵北星可以先修，但必须在 **10 分钟内**在台账里补登记（说明改了哪个文件、改了什么、怎么验证）。

---

## 二、四条铁律

### 1. 端口与数据库必须隔离

| 用途 | 端口 | 数据库 |
|---|---|---|
| **功能开发**（常驻服务，给同事演示） | `8020` | `data/task.db` |
| **灵北星**（临时验证，用完就关） | `8030` | `data/task_review.db` |

灵北星**不得**启停 8020、**不得**往 `task.db` 写测试数据。
（见「申请 #1」：需要 `app/database.py` 支持环境变量切换库路径。）

### 2. 契约先行

下面这些东西**跨文件共享**，改之前必须先写进「契约区」并知会另一方，否则会像 `archive is undefined` 那样炸 500：

- 数据库模型字段（表名、列名、关系）
- 路由路径与参数名
- **模板上下文变量名**（Jinja2 里用了但没传 → 500）
- 页面之间的跳转与查询参数

### 3. 改前读盘，别凭记忆

两边可能先后改同一个文件。**动手前必须重新读一次磁盘上的当前版本**，不要拿上下文里的旧内容当准。

### 4. 谁改谁自测

- 改功能的：跑 `python tests/test_archive_e2e.py`（需先起服务）
- 改模板的：至少打开受影响的页面确认渲染无 `undefined`
- 台账里登记一行，写清「改了什么 / 影响哪些文件 / 怎么验证的」

---

## 三、契约区（已冻结，改动需双方同意）

### 3.1 路由

| 路径 | 说明 |
|---|---|
| `/` | 台账总览 |
| `/docs`、`/docs/new`、`/docs/{id}` | **来文登记**（`/docs` 归来文，不归 API 文档） |
| `/docs/{id}/files`、`/docs/{id}/files/{fid}`、`/docs/{id}/files.zip` | 来文原件存档 |
| `/archive`、`/archive/{fid}` | 档案库全库检索 |
| `/tasks/{id}`、`/defs`、`/print/*` | 任务详情、周期定义、打印 |
| **`/api-docs`** | FastAPI 自带接口文档（**已从 `/docs` 挪到这里**，勿还原） |
| `/admin`、`/admin/depts`、`/admin/staffs`、`/admin/dicts`、`/admin/system` | **后台管理**（灵北星维护），全部为表单 POST + 303 |
| `/admin/system/backup`、`/admin/backup/{name}`、`/admin/backup/{name}/delete` | 一键备份 / 下载 / 删除备份 |
| `/admin/system/health`→`?check=1`、`/admin/system/clean-orphans` | 档案体检 / 清理孤儿文件 |
| `/admin/system/upgrade/check`、`/admin/system/upgrade/{token}`、`/admin/system/upgrade/{token}/apply`、`/admin/system/upgrade/rollback` | **代码升级**（2026-10-19 新增，灵北星）：上传 zip → 只读体检 → 确认页 → 执行；**只换程序文件，不碰 `data\`**。确认词「升级」/「回滚」。权限沿用 `system` |
| **`/admin/restore/from-local/{name}`** | **从本机已有备份发起还原**（2026-10-19 新增，灵北星）：GET，跳预检确认页。只读预检，不动数据 |
| `/admin/system/restore/check`、`/admin/system/restore/{token}`、`/admin/system/restore/{token}/apply` | **数据还原**（2026-10-19 新增，灵北星）：上传备份 zip → 只读预检 → 确认页（摊开「备份里 vs 现在」数据量对比）→ 执行。**只换 `data\task.db` 与 `data\archive\`，程序文件不动**；执行前无条件自动留退路 `data\backups\pre_restore_*.zip`。确认词「还原」。**权限是 `danger`（不是 `backup`）** —— 还原比备份危险得多 |
| `/admin/system/wipe`、`/admin/system/reset-demo` | **危险操作**，需表单确认词，服务端二次校验 |
| `/admin/types`、`/admin/types/create`、`/admin/types/{id}/update\|toggle\|move\|delete` | **任务类型**（灵北星维护，2026-10-14 新增，取代旧「办理阶段」），表单 POST + 303 |
| `/admin/types/{id}`、`/admin/types/{id}/steps/create`、`/admin/types/{id}/steps/{sid}/update\|toggle\|move\|delete` | 该类型下的**固定步骤**维护 |
| `/admin/phases` | **旧入口已退役** → 303 跳 `/admin/types`（保留跳转免得书签失效） |
| `/tasks/{id}/phases/apply-type` | **按任务类型铺整套阶段**（取代 `apply-template`）。入参 `type_id` + `operator`；**重名阶段跳过**、只认启用中的类型、时限按步骤天数倒排、归档任务拒绝 |
| `/defs/new`、`/defs/{id}/update` | 表单新增字段 `type_id`（可空）—— 周期定义挂类型后，每期实例自动铺阶段 |

### 3.2 模板上下文变量（页面用到的，路由必须传）

| 模板 | 必需变量 |
|---|---|
| `docs.html` | `docs`、`kw`、`years`、`year`、`has_file`、`archive`（含 `files`/`size_human`） |
| `doc_detail.html` | `doc`、`files`、`files_size`、`tasks`、`depts`、`staffs`、`categories`、`max_upload_mb` |
| `archive.html` | `rows`、`stats`、`empty_docs`、`years`、`kinds`、`categories`、`filters` |
| `base.html` | 全局注入，见 `app/templating.py` |
| `admin/*.html` | `nav` + 各页数据；全局函数 **`dict_options(kind)`**（读字典表，供登记表单下拉用） |
| `admin/restore.html` | `nav`、`info`（`inspect_backup` 结果：`counts`/`current`/`archive_files`/`warnings`/`backup_time`…）、`token`、`confirm_word`、`verinfo`、`ok`/`err`/`done` |
| `admin/system.html` | 原有一切 **+ 新增 `verinfo`（`version_service.version_info()`：版本号/说明/一致性）与 `free_space`** |
| `admin/phases.html` | **已删除**（页面并入 `/admin/types`） |
| `admin/types.html` | `nav`、`rows`（每项 `{t, steps, refs}`） |
| `admin/type_detail.html` | `nav`、`t`、`steps`、`step_refs`（`{step_id: 引用数}`）、`depts`、`staffs` |
| `doc_detail.html` | 原有一切 **+ 新增 `task_types`（启用中的类型列表，拆解行的类型下拉）与 `type_steps_json`（`{type_id: {name, steps[]}}`，供行内预览"将铺开几步"）** |
| `task_detail.html` | 原有一切 **+ 新增 `task_types` 与 `step_choices`（`[{tid, tname, step}]`，「新增阶段→从类型步骤取值」用）** |
| `defs.html` | 原有一切 **+ 新增 `types`**（周期定义的"任务类型"下拉用） |
| `index.html` | 原有一切 **+ 新增 `types` 与 `filters.type_id`**（台账按任务类型筛选） |

> ⚠️ **契约变更（2026-10-14，灵北星 v0.6.0）**：`phase_templates` 这个上下文变量**已废弃**，
> 换成上表的新变量。消费这些模板的路由只有 `docs.doc_detail` / `tasks.task_detail` / `tasks.ledger` /
> `defs.def_list` / `admin.types` / `admin.type_detail`，均已同步传参。
> 以后若另写路由复用这些模板，记得一并传，否则 Jinja 渲染 500。

> ⚠️ Jinja 坑：模板里 **别用 `xxx.items`** 访问字典里名为 `items` 的键 —— 会被解析成 dict 的 `items` 方法。
> 后台字典页因此把键名取为 `entries`。

### 3.3 数据表

`incoming_docs` / `doc_files` / `task_defs` / `tasks` / `task_phases` / `task_logs` / `task_attachments` / `task_files`
（v0.6.0 起再加 `task_types` / `task_type_steps`）

**后台管理新增（2026-10-14）**：

- 新表 `dict_items`（`kind`/`code`/`label`/`sort`/`is_default`/`active`/`remark`，`kind+code` 唯一）
- 新列 `departments.active`、`staffs.active`（布尔，默认 1）
- 加列由 `app/database.py::_ensure_columns()` 在 `init_db()` 时**幂等补列**（PRAGMA 检查 + `ALTER TABLE ADD COLUMN`）
  → **老库不需要删库迁移**。以后给老表加列，请把列写进 `_ensure_columns()` 的 `wanted` 字典。
- 可维护字典的分类常量在 `models.py::DICT_KINDS`；出厂值在 `admin_service.py::DICT_DEFAULTS`

**任务类型 + 固定步骤（2026-10-14，v0.6.0，取代旧的办理阶段模板）**：

- 新表 `task_types`（`name`(唯一)/`remark`/`sort`/`active`）与
  `task_type_steps`（`type_id`/`seq`/`name`/`deliverable`/`dept`/`owner`/`days`/`remark`/`active`，
  **唯一约束是 `(type_id, name)`** —— 不同类型可以有同名步骤）—— 由 `create_all` 直接建
- 新列（由 `_ensure_columns()` 幂等补）：`tasks.type_id`、`task_defs.type_id`、`task_phases.dept`、`task_phases.result`（v0.6.1，办理结果，打印单展示）
- **旧表 `phase_templates` 不删**：`app/database.py::_archive_legacy_phase_templates()` 在 `init_db()` 时
  改名为 `_archived_phase_templates` 归档保留（数据可查、不再参与逻辑）
- 出厂 4 类（费用标准增加 / 通用办理流程 / 制度修订 / 按月自查）在
  `admin_service.py::TASK_TYPE_DEFAULTS`，由 `ensure_task_type_defaults()` **仅在类型表为空时**写入
- **契约**：`task_phases.name` 与类型步骤**按名称字符串对应**（不是外键），但引用校验与"同步历史"
  **只在本类型任务范围内**（`step_refs()` 按 `Task.type_id` 过滤）；类型本身用外键，改名无需同步
- 时限倒排算法在 `task_service.py::plan_phase_due_dates()`：按各步 `days` 比例切分下达日~完成时限区间，
  **末步严格对齐完成时限**；铺阶段入口 `task_service.py::apply_type_phases()`
- `reset_demo_data()` 会清空 `task_types` 并调 `ensure_task_type_defaults()` 重建；
  `wipe_business_data()` **保留**它（与科室/人员/字典同级，属配置不属台账）

**发文 → 来文导入（2026-11-30，大杨指派灵北星开发）**：

- 新表 `issued_docs`（发文）：`doc_no`/`title`/`issuer_dept`(发文科室)/`receive_depts`(接收科室，逗号分隔)/
  `issue_date`/`deadline`/`secrecy`/`urgency`/`importance`/`summary`/`remark`/
  `created_by`/`created_at`/`updated_at`/`source_doc_id`(由哪条事件导入而来，可空)。
  附件沿用 `doc_files` 表？**不**——发文附件独立存 `data/archive/issued/<年>/issued<ID>/`，
  用新表 `issued_files`（与 `DocFile` 同构，`issued_id` 外键），导入事件时复制文件到事件档案。
- 新列 `departments.can_issue`（布尔，默认 0）：科室是否允许发文；由 `_ensure_columns` +
  迁移 m_0012 幂等补列。侧栏「发文登记」菜单按当前用户科室的 `can_issue` 显示。
- 新路由：`/issued`、`/issued/new`、`/issued/new`（POST）、`/issued/{id}`、
  `/issued/{id}/edit`、`/issued/{id}/delete`、`/issued/{id}/files`、`/issued/{id}/files/{fid}`、
  `/issued/{id}/files.zip`；事件登记侧新增 `/docs/new/from-issued`（来文登记导入页）。
- 新模板 `templates/issued/*.html`、`templates/docs_from_issued.html`；
  模板上下文：`issued.html`→`rows/kw/year/years/depts`；`issued_form.html`→`row/today_str/depts/max_upload_mb`；
  `issued_detail.html`→`row/files/files_size/receive_list`；
  `docs_from_issued.html`→`rows/depts/dept/selected/id/today_str`（`selected` 为选中的发文记录）。
- 全局模板函数新增 `can_issue(user)`（读科室 can_issue，管理员全放行），供 base.html 侧栏用。

> ⚠️ 术语例外：第七节「全站统一用事件、不出现来文」在本功能里**仅对来文登记入口破例**
> （大杨 2026-11-30 明确要求「事件登记/来文登记」二选一弹窗），其余显示文案仍用「事件」。

---

## 四、申请区

> 格式：申请人先写「申请正文」，另一方在下面回「同意 / 不同意 + 理由」。
> 批准后由**领地所有者**自己动手改，申请人不代改。

### 申请 #1　database.py 支持环境变量指定数据库与档案目录

- **申请人**：灵北星
- **目的**：让审查/验证能用独立库（`data/task_review.db`）跑，不污染正式台账 `task.db`
- **领地所有者**：功能开发（`app/database.py`、`app/config.py`）
- **建议补丁**（`app/database.py`）：

```python
import os

_env_db = os.environ.get("TASK_DB", "").strip()
if _env_db:
    DB_PATH = Path(_env_db)
    if not DB_PATH.is_absolute():
        DB_PATH = BASE_DIR / DB_PATH
else:
    DB_PATH = DATA_DIR / "task.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
```

- `app/config.py` 里 `ARCHIVE_DIR` 同理支持 `TASK_ARCHIVE_DIR` 环境变量
- **兼容性**：不设环境变量时行为与现在完全一致，零风险
- **状态**：⏳ 待功能开发确认（**不再是阻塞项**：灵北星已改用"测试内 monkeypatch 路径常量"的办法跑独立库，申请 #1 变成锦上添花）

### 申请 #2　全局表单校验错误处理（消灭裸 JSON 422）

- **申请人**：灵北星（2026-10-14）
- **背景**：佐证材料空提交曾把 422 校验 JSON 直接甩给浏览器用户（截图实证）。本次只修了 `/tasks/{tid}/attachment` 一处，但**其他带 `Form(...)` 必填字段的表单都有同类隐患**——任何插件/异常导致字段缺失，用户就会看到一屏英文 JSON。
- **领地所有者**：功能开发（`app/main.py`）
- **建议补丁**：

```python
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse

@app.exception_handler(RequestValidationError)
async def friendly_validation_error(request: Request, exc: RequestValidationError):
    # 浏览器表单提交缺字段：回到来源页并给中文提示，不甩 JSON
    referer = request.headers.get("referer") or "/"
    sep = "&" if "?" in referer else "?"
    msg = quote("提交的内容不完整或格式不对，请检查后重试。")
    return RedirectResponse(f"{referer}{sep}err={msg}", status_code=303)
```

- **注意**：落地前先跑 `tests/test_archive_e2e.py`，确认没有断言依赖 422 响应；若有，测试同步改为断言 303 + err 参数
- **状态**：⏳ 待功能开发确认

---

## 五、已知问题（灵北星审查发现，交功能开发处置）

| 编号 | 级别 | 问题 | 证据（文件:行） | 建议 | 状态 |
|---|---|---|---|---|---|
| R-01 | P2 | 打包下载在内存里拼 zip：单文件上限 100MB × 一次最多 30 个，极端情况吃光内存 | `app/services/archive.py:268` `buf = BytesIO()` | 改用 `tempfile.SpooledTemporaryFile` 或落临时文件后 `FileResponse` | ⏳ 待处理 |
| R-02 | P3 | 档案库统计把全表记录读进 Python 再累加，文件多了会慢 | `app/services/archive.py:311` `sum(f.size or 0 for f in db.query(DocFile).all())` | 换成 `func.sum(DocFile.size)` | ⏳ 待处理 |
| R-03 | ✅ 已缓解（v0.7.0） | ~~存档/删除接口无登录校验，内网任何人可直接 POST 删除来文与原件；无 CSRF 防护~~ → **全站登录校验已落地（v0.7.0）**，未登录访问任何页面（含 `docs.py` 的存档/删除接口）都跳 `/login`，内网裸 POST 不再能触发。**CSRF 防护仍待办**（表单未带 token） | `app/routers/admin.py`、`app/routers/docs.py:400`、`docs.py:306`、`app/main.py`(auth_middleware) | 8020 实测未登录 POST 被拦跳登录；CSRF token 可后续单独加 | 2026-10-15 完成 |
| R-04 | ✅ 已落地 | ~~任务佐证材料仍是清单制（`task_attachments` 只有名称与状态），未接真实文件上传~~ → 已由灵北星实现（大杨直接指派）：新增 `task_files` 表 + `archive/tasks/` 存档 + 上传/预览/删除/打包路由 + 打印稿体现 | `app/models.py`、`app/services/archive.py`、`app/routers/tasks.py`、`templates/task_detail.html`、`templates/print/detail.html` | 自测 20 项 + 来文侧回归 75 项全过 | 2026-10-14 完成 |
| R-05 | ✅ 已落地（v0.7.0，方案①） | ~~**后台管理模块与全站一样没有登录校验**~~ → **已落地全站登录 + 三级角色（管理员/特权用户/普通用户）+ 后台 7 模块按模块勾选授权**（大杨直接指派功能开发做）。`/admin/system/wipe`、`reset-demo`、`backup/*/delete` 等危险操作现在需登录且按角色/模块授权才能触发 | `app/routers/admin.py`、`app/auth.py`、`app/main.py` | 见 CHANGELOG 2026-10-15 下午条；8020 实测普通用户禁后台、特权用户按模块授权、管理员专属用户管理 | 2026-10-15 完成 |
| R-06 | ✅ 已修复 | 灵北星自测的"档案体检"把**系统自动生成的目录说明**（`_来文档案目录.txt`、`_任务佐证目录.txt`）误判成孤儿文件 —— 若点"清理孤儿文件"会删掉用户档案里的目录说明。**在正式数据上实测撞到（报 4 个孤儿，实际全是目录说明）** | `app/services/admin_service.py::archive_health` | 已排除 `_` 前缀文件并单列计数；新增 3 项断言锁死 | 2026-10-14 完成 |
| R-07 | P1 | **`tests/test_archive_e2e.py` 未跟随 v0.7.0 全站登录鉴权**：脚本用裸 `requests`、无登录会话，POST 全被中间件 303 跳 `/login`，导致第 1 步即崩（`ValueError: int('new')`），**75 项端到端自测目前整体不可用**；且第 [0] 项硬编码版本断言 `0.6.1` 与当前 `0.7.0` 不符。**这是测试脚本自身问题，非应用缺陷**（同环境用带登录的 `tests/review/test_deploy_verify.py` 21 项全过可证） | `tests/test_archive_e2e.py`（第 106 行版本断言、第 136 行取 doc_id） | ① 脚本开头改用 `requests.Session()` 并 POST `/login`（admin/admin123）建立会话后再跑；② 版本断言改为读 `/healthz` 返回值动态比对，别硬编码 | ⏳ 待功能开发处理 |
| R-08 | P1 | **登录无暴破防护**：`POST /login` 无失败计数/锁定/延迟，公网可无限试密码（pbkdf2 减速有限）。**公网部署后升级为紧急** | `app/routers/auth.py:29-44` | 建议：内存计数器按 IP+用户名，5 次失败锁 15 分钟；不引第三方依赖。详见 `reviews/安全审查报告_20261024.md` | ⏳ 待处理 |
| R-09 | P1 | **默认管理员 admin/admin123**（`ensure_default_admin`）：公网上是扫描器第一组试撞凭据，未改密即等于开门。**运维紧急项：大杨立即改密**；代码层后续加首次登录强制改密 | `app/auth.py` | 先改密（运维），再补强制改密逻辑 | ⏳ 待处理 |
| R-10 | P1 | **登录 open redirect**：`next` 参数未校验直接跳转，`/login?next=https://evil.com` 登录后跳外站钓鱼 | `app/routers/auth.py:25`、`auth.py:40` | 只允许以 `/` 开头且不以 `//`、`/\` 开头的 next，否则回 `/`。三行守卫 | ⏳ 待处理 |
| R-11 | P2 | `/api-docs` 未登录可访问（白名单豁免），公网暴露全部路由结构 | `app/main.py:51` | 公网部署时从 `_WHITE` 移除或加开关 | ⏳ 待处理 |
| R-12 | P2 | 全站明文 HTTP，会话 cookie 可被嗅探重放（公网链路） | 部署面（uvicorn 直听 8020） | Nginx 反代 + HTTPS，8020 只听 127.0.0.1；上 HTTPS 后补 `secure=True` | ⏳ 待处理 |

---

## 六、新会话开工检查单

0. **涉及"加模块 / 开分支 / 分产品线"的活，先读 `docs/分支与模块管理规范.md`**（2026-12-04 大杨拍板：一条 main 主干 + 短期 feature 分支 + 模块开关，不开长期产品线分支）。
1. 读 `COLLAB.md`（本文件）与 `collab/CHANGELOG.md` 最新几行
2. 确认自己要改的文件是不是自己的领地
3. 不是自己的 → 在「申请区」提申请，别直接改
4. 动手前重新读一次磁盘上的目标文件
5. 改完自测 + 在台账登记一行

---

## 七、术语变更：全站「来文」→「事件」（2026-10-16，大杨直接指派）

- 大杨要求把「来文登记」改成「事件登记」，问过范围后选择**全站统一改成「事件」**：模板、前端资源、README、`app/` 里的显示文案与注释共 **202 处**已统一改名。
- **只动文案，不动契约**：路由 `/docs`、表名 `incoming_docs` / `doc_files` / `task_files`、字段 `doc_id`、模板上下文变量名**全部原样**。契约区 3.1 / 3.2 / 3.3 不受影响，不用改调用方。
- **生成文件名跟随**：档案目录索引 `_来文档案目录.txt` → `_事件档案目录.txt`。旧目录里残留的旧名文件会在下次写索引时自动清理（见 `app/services/archive.py::write_doc_index` 末尾的兼容分支）。
  ⚠️ 该分支里有「来文」两个字，是**有意保留的旧文件名**，不是漏改，勿"顺手改掉"。
- 本章程与 `collab/CHANGELOG.md` 里的历史条目（如 R-03 / R-06 提到的 `_来文档案目录.txt`）属历史记录，不回改。
- **往后新写的代码、页面文案、README 统一用「事件」**，不要再出现「来文」。
- 待确认的小尾巴：「事件单位」（原「来文单位」）读起来略生硬，大杨还没定是否改成「来源单位 / 事件来源」，改动前先问。
