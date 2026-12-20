# 任务管理系统 REST API v1

给外部脚本 / 系统 / AI 程序化调用任务管理系统的 HTTP 接口。与主程序一起发版，无需额外组件。

- 基础路径：`/api/v1`
- 接口文档（Swagger）：`/api-docs`（搜索 "REST API v1" 分组）
- 版本：`1.1.0`（主程序 v0.15.0 起内置；v1.1.0 新增建任务与对接字段）
- 变更：`GET /meta` 会返回当前 `api_version` 与完整端点清单，对接方启动时可读它自检。

> **v1.1.0 新增（WorkMG 桌面工作台对接）**：`POST /tasks` 建任务、`external_ref` 幂等键、
> `GET /types`、`dicts?kind=status` 真实状态清单、`tasks` 补 `doc_id/doc_no/updated_at`、
> `updated_since` 增量拉取。详见下方各节。

---

## 一、鉴权

所有业务端点都要求在请求头带一把 **AI 助手密钥**：

```
Authorization: Bearer tm_xxxxxxxxxxxxxxxxxxxxxxxx
```

- 密钥从网页侧栏「AI 助手密钥」生成（和本地 MCP 用的是同一把，不用另办）。
- 密钥明文只显示一次；库里只存哈希。撤销 / 账号停用后，下一次调用立即失效。
- 权限与网页账号**完全一致**：管理员看全院，普通用户只看本科室 + 私密授权任务。
- 无令牌 / 令牌无效 → `401`，返回 JSON（**不会**跳登录页）：

```json
{ "ok": false, "error": { "code": "unauthorized", "message": "令牌无效、已撤销或账号已停用" } }
```

唯一例外：`GET /api/v1/meta` 无需令牌，可匿名读取端点清单（方便对接方自查）。

---

## 二、响应格式

成功：

```json
{ "ok": true, "data": <结果>, "total": 38, "limit": 50, "offset": 0 }
```

失败：`{ "ok": false, "error": { "code": "...", "message": "...", "problems": [...] } }`
（`problems` 是 v1.1.0 新增的可选数组：建任务校验失败时**逐条**列出所有问题，前端可一次展示。）

| HTTP | code | 含义 |
|---|---|---|
| 401 | unauthorized | 缺令牌 / 令牌无效 |
| 403 | forbidden | 无权访问该任务/事件，或无权催办 |
| 404 | not_found | 任务/事件不存在 |
| 400 | invalid_status / invalid_arg | 状态流转非法 / 参数不合法 |

---

## 三、只读端点

| 方法 | 路径 | 说明 | 主要参数 |
|---|---|---|---|
| GET | `/meta` | 端点清单（免鉴权） | — |
| GET | `/me` | 当前令牌身份、角色、权限、模块 | — |
| GET | `/stats` | 台账统计（与首页同口径） | `year` |
| GET | `/tasks` | 任务列表（分页） | `year,status,dept,keyword,view,type_id,doc_id,def_id,include_archived,updated_since,limit,offset` |
| GET | `/tasks/detail` | 单任务详情 | `code` 或 `id`（二选一） |
| GET | `/docs` | 事件列表（分页） | `year,keyword,topic,limit,offset` |
| GET | `/docs/detail` | 单事件详情 + 关联任务 | `id` 或 `doc_no` |
| GET | `/dicts` | 字典项 | `kind`（`status`/secrecy/urgency/importance/topic…） |
| GET | `/depts` | 科室清单 | — |
| GET | `/staffs` | 人员清单 | `dept` |
| GET | `/types` | 启用的任务类型（建任务 `type_id` 用） | — |

**参数说明**

- `status`：`open` / `overdue` / `due_soon` / `closed_pending` / 具体状态值（如 `doing`、`archived`）；留空默认不含已归档。
- `view`：`main`（主线视图，周期任务只留最新一期、整改任务折进链里）/ `all`（全部）。
- `topic`：`none` 查未归专题的事件；传专题名精确匹配。
- `limit` 最大 500，默认 50；`offset` 默认 0。所有整型参数传空串按未填处理，不会 422。
- `updated_since`（v1.1.0）：增量拉取，格式 `YYYY-MM-DD HH:MM:SS`（或 ISO `T` 分隔），只返回该时刻之后更新过的任务。配合列表项里的 `updated_at` 做增量同步。格式非法返回 `400 invalid_arg`。

**`tasks` 列表项字段（v1.1.0 新增 3 个）**：`doc_id`（所属事件 id，独立任务为 null）、
`doc_no`（事件文号，独立任务为空串）、`updated_at`（`YYYY-MM-DD HH:MM:SS`，做增量用）。

**`dicts?kind=status`——站点真实状态清单（10 态，务必以此为准）**：

对接需求示例里只列了 5 态、且标签写的是「办理中/已完成」，与站点实际不一致。
请**按本接口返回值做映射**，不要按旧示例写死：

| value | label | group |
|---|---|---|
| not_started | 未开始 | main |
| doing | 进行中 | main |
| reviewing | 待审核 | main |
| done | 已办结 | main |
| rectifying | 整改中 | workflow |
| shelved | 暂搁置 | workflow |
| rect_denied | 无需整改 | workflow |
| rejected | 已退回 | workflow |
| resubmit | 重新提交 | workflow |
| archived | 已归档 | main |

其中 `closed`（已收尾）口径为 `done` / `archived` / `rect_denied`；`shelved`（暂搁置）仍算在办、仍算逾期。

**示例**

```bash
TOKEN="tm_你的密钥"
# 本月在办任务（最多 20 条）
curl -H "Authorization: Bearer $TOKEN" \
  "http://<host>:8020/api/v1/tasks?status=open&limit=20"
```

---

## 四、写端点（两段式确认）

写操作**默认只预览、不落库**。确认无误后，用**完全相同的参数**重发并加
`confirm: true`（或请求头 `X-Confirm: true`）才真正写入。所有写入都记审计痕迹（操作人记为 `API:<用户名>`）。

| 方法 | 路径 | 说明 | 参数 |
|---|---|---|---|
| POST | `/tasks` | **创建任务**（v1.1.0，支持幂等） | 见「4.1 创建任务」 |
| POST | `/tasks/status` | 状态流转 | `code`/`id`, `status`, `note`, `force` |
| POST | `/tasks/log` | 追加办理记录 | `code`/`id`, `content`, `action` |
| POST | `/tasks/urge` | 催办 | `code`/`id`, `note` |

### 4.1 创建任务 `POST /tasks`（v1.1.0）

方案 A：**任务可以不挂事件**——`doc_id` / `doc_no` 都留空时建独立任务；也可二选一填入挂到已有事件下。

请求体：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | str | 是 | 任务标题 |
| `dept` | str | 是 | 承办科室，须在科室清单中（校验不通过逐条返回） |
| `doc_id` / `doc_no` | int/str | 否 | 二选一挂事件；都空 = 独立任务 |
| `content` | str | 否 | 任务说明 |
| `handle_dept` | str | 否 | 主办科室，空则同 `dept` |
| `owner` | str | 否 | 责任人；空则取令牌账号关联的人员名 |
| `due_date` | str | 否 | `YYYY-MM-DD`，不得早于当天 |
| `priority` | str | 否 | `high/mid/low` 或 `高/中/低`，默认 `mid` |
| `type_id` | int/str | 否 | 启用的任务类型 id（见 `/types`）；空则用默认 |
| `deliverable` | str | 否 | 交付物要求 |
| `external_ref` | str | 否 | **幂等键**，如 `workmg:42`（≤100 字符） |
| `confirm` | bool | 否 | 默认 false 仅预览 |

**权限**：管理员 / privileged 任意科室；普通账号只能在令牌账号绑定的本科室建任务，且需有「任务台账」模块权限，否则 `403 forbidden`。

**幂等**：同一 `external_ref` 重复提交，无论是否 `confirm`，都返回已建过的那条任务并带 `idempotent: true`，**不会重复创建**。网页手工建的任务该键为空，SQLite 唯一索引里 NULL 互不冲突，不受影响。

**整批校验**：任一字段不合法 → `400 invalid_arg` + `error.problems` 逐条列出原因，**整批不落库**（不会建一半）。

```bash
# 预览（不落库）
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title":"政策落实","dept":"医保办","external_ref":"workmg:42"}' \
  http://<host>:8020/api/v1/tasks
# 确认（同参数 + confirm）
curl -X POST -H "Authorization: Bearer $TOKEN" -H "X-Confirm: true" -H "Content-Type: application/json" \
  -d '{"title":"政策落实","dept":"医保办","external_ref":"workmg:42","confirm":true}' \
  http://<host>:8020/api/v1/tasks
```

确认返回：`{ "ok": true, "dry_run": false, "data": { "id": 88, "code": "RW-2026-0088", "status": "not_started", "status_label": "未开始", "idempotent": false } }`

**对接方注意——状态映射请读接口，不要照抄旧文档**：

| 对接需求草案里的示例 | 站点实际 |
|---|---|
| 5 个状态 | **10 个状态** |
| `doing` = "办理中" | `doing` = **"进行中"** |
| `done` = "已完成" | `done` = **"已办结"** |

`GET /dicts?kind=status` 返回 `{value, label, group}` 数组（`group=main` 主线 / `workflow` 整改退件），共 10 态，请以接口返回为准做映射。`GET /types` 里的 `period` 字段站点任务类型无此概念，恒为 `"none"`。

**示例：先预览**

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"code":"RW-2026-0010","status":"reviewing"}' \
  http://<host>:8020/api/v1/tasks/status
```

返回（不落库）：

```json
{ "ok": true, "dry_run": true,
  "data": { "task": "RW-2026-0010", "from": "doing", "to": "reviewing", "allowed": true },
  "how_to_confirm": "确认后同参数重发并加 confirm=true 或 X-Confirm: true" }
```

**再确认**

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "X-Confirm: true" -H "Content-Type: application/json" \
  -d '{"code":"RW-2026-0010","status":"reviewing","note":"材料齐备，提交审核"}' \
  http://<host>:8020/api/v1/tasks/status
```

返回：`{ "ok": true, "dry_run": false, "data": { "task": "...", "status": "reviewing", "status_label": "待审核" } }`

**状态机**：`not_started → doing → reviewing → done → archived` 为主线；
另有 `rectifying / shelved / rect_denied` 整改出口，`rejected` 为办理科室拒收。
非法边（如 `reviewing → archived`）返回 `400 invalid_status`。归档前若有未完成项会被拦，
确需强制可加 `force: true`（留强制归档痕迹）。

---

## 五、与本地 MCP 的关系

- 两者共用同一把 AI 密钥、同一套 `app.services` 业务规则和可见性口径。
- MCP 是给 AI 助手按工具名调用的协议（不进发版包，属付费增值）；本 REST API 是标准 HTTP，随主程序发版。
- 写操作的 dry-run→confirm 两段式、审计留痕规则两者一致。
