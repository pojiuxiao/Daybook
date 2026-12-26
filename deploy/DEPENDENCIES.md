# 环境依赖清单

> 适用于：**任务管理系统 v0.7.0**
> 部署目标：单位内网服务器（Windows Server 2012 R2 / 2016 / 2019 或 Windows 10/11）
> 更新日期：2026-10-16

---

## 一、总览

本系统是一个**单机 Python Web 应用**，数据库用 **SQLite 单文件**（随程序走）。

| 类别 | 是否需要 | 说明 |
|---|---|---|
| Python 运行时 | ✅ **必需** | 唯一的外部运行时依赖 |
| pip 第三方包 | ✅ **必需** | 9 个包，见下表 |
| 数据库服务器 | ❌ **不需要** | SQLite 内嵌，无需装 MySQL / SQL Server / Oracle |
| Web 服务器（IIS/Nginx） | ❌ **不需要** | 自带 uvicorn |
| .NET / Java 运行时 | ❌ **不需要** | |
| Node.js | ❌ **不需要** | 纯后端渲染，前端无构建步骤 |
| 网络连通性 | ❌ **不需要外网** | 支持完全离线部署 |

---

## 二、Python 版本要求

| 项 | 要求 |
|---|---|
| 最低版本 | **Python 3.10** |
| 推荐版本 | **Python 3.11 / 3.12 / 3.13** |
| 位数 | 必须与目标系统匹配（现在基本都用 **64 位**） |
| 安装方式 | 官网安装包或离线安装包，安装时**务必勾选 "Add Python to PATH"** |

**为什么最低 3.10**：代码使用了 `X | None` 联合类型注解和 `from __future__ import annotations`，3.9 及以下会在导入时报错。

**验证命令**：

```bat
python --version
```

应输出 `Python 3.10.x` 及以上。若提示"不是内部或外部命令"，说明没装或没加 PATH。

---

## 三、pip 第三方包清单

> 文件位置：`requirements.txt`

### 3.1 必需包（缺任何一个都启动不了）

| 包名 | 本机验证版本 | 作用 | 缺了会怎样 |
|---|---|---|---|
| `fastapi` | 0.141.1 | Web 框架（路由、请求处理） | 启动即 `ModuleNotFoundError` |
| `uvicorn[standard]` | 0.52.1 | ASGI 服务器（把应用跑起来） | 启动即报错 |
| `sqlalchemy` | 2.1.4 | ORM（数据库读写） | 启动即报错 |
| `jinja2` | 3.1.6 | 页面模板渲染 | 页面 500 |
| `python-multipart` | 0.0.32 | 表单与**文件上传**解析 | 上传附件功能报错 |
| `openpyxl` | 3.1.5 | 台账**导出 Excel** | 启动即报错（模块顶部硬导入） |
| `cryptography` | 51.0.1 | 序列号授权**验签与状态文件加解密** | 序列号功能挂载失败，资产管理跳依赖说明页 |
| `qrcode` | 8.3.1 | 激活页**生成查询二维码图片** | 二维码退化为纯文本 token |
| `Pillow` | 13.0.0 | 二维码 PNG 渲染 | 二维码退化为纯文本 token |

> ⚠️ `openpyxl` 虽然在 `print_views.py` 顶部硬导入，属于**必需项**，不能省。
>
> ⚠️ 后 3 个是**序列号授权（P02）依赖**：`cryptography` 为硬依赖，缺了资产管理会被拦到「依赖安装说明」页；`qrcode` / `Pillow` 只影响二维码图片渲染。

### 3.2 依赖树说明

上面 6 个包会自动带入下表这些间接依赖，**不用手动安装**：

| 间接依赖 | 由谁带入 |
|---|---|
| `starlette` | fastapi |
| `pydantic` / `pydantic_core` | fastapi |
| `anyio` / `sniffio` / `idna` | starlette / anyio |
| `click` / `h11` / `colorama` | uvicorn |
| `httptools` / `watchfiles` / `websockets` / `python-dotenv` / `PyYAML` | uvicorn[standard] 的 `[standard]` 附加项 |
| `greenlet` | sqlalchemy |
| `MarkupSafe` | jinja2 |
| `et-xmlfile` | openpyxl |
| `typing_extensions` | 多个包共用 |

---

## 四、系统层前置要求

| 项 | 说明 | 检查方法 |
|---|---|---|
| **VC++ 运行库** | Python 3.10+ 依赖 **Visual C++ Redistributable 2015-2022 (x64)**。若 Python 能正常运行则已具备 | `python --version` 能输出即 OK |
| **端口 8020 可用** | 默认监听 8020；被占用则需改端口或用 `netstat` 查出占用进程 | `netstat -ano \| findstr ":8020"` |
| **磁盘空间** | 程序约 50 MB；档案按扫描件体积增长，建议预留 **10 GB 以上** | 看服务器磁盘剩余 |
| **写权限** | 程序目录需可写（`data/` 下要建库和存档案） | 建议放在非系统盘，如 `D:\taskhub` |
| **浏览器** | 客户端用 Chrome / Edge / 360 等现代浏览器 | 服务器本身不需要浏览器 |
| **防火墙** | 要让局域网其他电脑访问，需放行 8020 端口 | `install.bat` 会自动加规则（可跳过） |

---

## 五、离线（无外网）部署所需文件

内网服务器通常**连不上 pip 官方源**，所以必须提前在有网的机器上把包下载好。

### 5.1 需要下载的 wheel 包

在**有网的机器**上执行（用于生成离线包）：

```bat
cd 项目目录
python -m pip download -r requirements.txt -d deploy\wheels --only-binary=:all:
```

> 如果某个包没有现成 wheel，去掉 `--only-binary=:all:` 让它下载源码包。

### 5.2 离线包内容预期

`deploy\wheels\` 目录里应该有一批 `.whl` 文件，大致包含：

```
fastapi-*.whl
uvicorn-*.whl
sqlalchemy-*.whl
jinja2-*.whl
python_multipart-*.whl
openpyxl-*.whl
cryptography-*.whl
qrcode-*.whl
pillow-*.whl
starlette-*.whl
pydantic-*.whl
pydantic_core-*.whl
anyio-*.whl
click-*.whl
h11-*.whl
greenlet-*.whl
MarkupSafe-*.whl
et_xmlfile-*.whl
... (以及 uvicorn[standard] 的附加项)
```

**下载时的注意事项**：

1. **平台要一致**：下载机的 Python 版本和操作系统位数要跟服务器一致，否则 wheel 装不上。
   - 若下载机是 64 位 Windows + Python 3.12 → 服务器也应是 64 位 + Python 3.12（或同小版本）。
2. **`pydantic_core` 和 `greenlet` 是二进制包**，对平台最敏感，务必确认下对了（文件名里带 `win_amd64`）。
3. 下载完把整个 `wheels` 目录随项目一起拷到服务器。

### 5.3 离线安装命令

服务器上执行：

```bat
.venv\Scripts\python.exe -m pip install --no-index --find-links=deploy\wheels -r requirements.txt
```

`install.bat` 会**自动检测** `deploy\wheels` 目录是否存在：有就走离线安装，没有就走在线安装。

若服务器只需补装序列号授权依赖（前 6 个包已装好），可执行：

```bat
.venv\Scripts\python.exe -m pip install --no-index --find-links=deploy\wheels cryptography qrcode Pillow
```

自检：

```bat
.venv\Scripts\python.exe -c "import cryptography, qrcode, PIL; print('序列号依赖就绪')"
```

---

## 六、检查与安装顺序（推荐）

```
1. 装 Python 3.10+           → 勾选 Add to PATH
2. 跑 deploy\check_env.bat   → 逐项体检，看缺什么
3. 按提示补齐缺失项          → 缺 Python 装 Python；缺包由 install.bat 自动装
4. 跑 deploy\install.bat     → 建环境 + 装依赖 + 初始化数据库 + 生成配置
5. 跑 run.bat 或装服务       → 启动，浏览器访问 http://服务器IP:8020
6. 登录 admin / admin123     → 立刻改密码
```

---

## 七、版本对照速查

| 组件 | 系统要求 | 本机验证版本 |
|---|---|---|
| Python | ≥ 3.10 | 3.13.12 |
| fastapi | 不锁定，用新版即可 | 0.141.1 |
| uvicorn | — | 0.52.1 |
| sqlalchemy | — | 2.1.4 |
| jinja2 | — | 3.1.6 |
| python-multipart | — | 0.0.32 |
| openpyxl | — | 3.1.5 |

> 本项目 `requirements.txt` **不锁版本号**，装到的是当时最新版。若严格追求"和开发机一致"，可把本表右列版本写进 `requirements.txt`（如 `fastapi==0.141.1`）。
