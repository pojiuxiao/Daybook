# Linux 部署实战案例：麒麟 V10 内网服务器

> 记录时间：2026-11-29
> 目标：把任务管理系统 v0.12.0 Linux 版部署到内网麒麟服务器
> 结果：✅ 部署成功，服务 `active (running)` + 开机自启，`healthz` 返回 200
> 用途：给大杨（Linux 加强）留的实战教材，下次部署照这个避坑

---

## 一、环境背景

| 项 | 实际情况 |
|---|---|
| 服务器系统 | 麒麟 V10（Kylin Linux Advanced Server 10），**yum 系**，不是 Ubuntu |
| 网络 | 内网，但**能上外网**（`curl -I https://pypi.org/simple/` 返回 200） |
| 服务器 Python | 自带 Python 2.7.18，`python3` 没装；yum 源里 python3 只有 **3.7.9**（不够用） |
| 本地系统 | Windows，装了 PowerShell 和 Git Bash（**两种终端命令不能混用**） |
| 登录账号 | `daybook`（无 sudo 权限）→ 切 root 操作 |
| 部署目录 | `/opt/taskhub` |
| 服务端口 | 8020 |

---

## 二、踩坑全记录（按时间顺序）

### 坑 1：Git Bash 里 scp 报 `Could not resolve hostname d`
- **现象**：`scp "D:\workspace\...\包.zip" root@IP:/tmp/` → `ssh: Could not resolve hostname d`
- **根因**：Git Bash（MSYS）把 Windows 路径里的 `D:` 当成了远程主机名，实际去连一台叫 `d` 的机器
- **解法**：分清终端——
  - PowerShell：直接用 Windows 路径 `D:\...`
  - Git Bash：用 `/d/...`，或 `cd` 到目录后只传纯文件名
- **预防**：手册「办法 B」已加红字提示

### 坑 2：PowerShell 里 scp 报 `No such file or directory`
- **根因**：文件名日期敲错——本地实际是 `..._0935.zip`，敲成了 `..._0934.zip`
- **解法**：`ls` 本地目录核对准确文件名，或直接用通配符 `*Linux版*.zip`
- **经验**：长文件名别手敲，复制粘贴最稳

### 坑 3：SSH 首次连接的 `yes/no` 敲不进去
- **现象**：`Are you sure you want to continue connecting (yes/no)?` 反复提示，输入无效
- **根因**：**中文输入法**拦截了 `yes`
- **解法**：
  - 切英文输入法（任务栏显示「英」），完整输入 `yes` 回车
  - 或绕开提问：`scp -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL ...`
- **经验**：Linux 终端里所有英文命令/确认，先切英文输入法

### 坑 4：`daybook 不在 sudoers 文件中。此事将被报告。`
- **根因**：账号没有管理员权限，密码输对也没用
- **解法**：
  - 有 root 密码 → `su -` 切换（本次采用）
  - 没 root 密码 → 找运维 `usermod -aG wheel daybook`，退出重登
- **预防**：手册「开工前」已加 sudo 自检

### 坑 5：`sudo: apt: 找不到命令`
- **根因**：麒麟是 yum 系，没有 apt
- **解法**：yum 系一律用 `yum install -y ...`
- **经验**：先 `cat /etc/kylin-release` / `cat /etc/redhat-release` 认清发行版，别照抄 Ubuntu 命令

### 坑 6：`unzip: cannot find or open ...zip`
- **误判**：以为没装 unzip，想去装 unzip（其实 unzip 是好的）
- **根因**：文件根本没传到服务器（坑 1、2 没传成功）
- **解法**：先 `ls -l /tmp/*.zip` 确认文件在不在，再决定是重传还是装工具
- **经验**：报错先看"文件在不在"，别急着装软件

### 坑 7：解压时中文文件名乱码
- **现象**：`deploy/ixyUxHXtXcQ4UM.md` 这类乱码文件名
- **根因**：zip 在 Windows 打包时中文文件名用 GBK 编码，Linux unzip 按 UTF-8 解码
- **影响**：**不影响部署**——乱码的只是 `deploy/*.md` 说明文档；程序代码和 `.sh` 脚本全是英文文件名，正常解压
- **解法**：不用管

### 坑 8：`python3 -V` 刷出一堆内部加载信息 / 掉进 `>>>`
- **现象**：满屏 `# /usr/lib64/python2.7/...`，最后停在 `>>>` 提示符
- **根因**：把 `-V`（大写，版本号）敲成了 `-v`（小写，verbose 模式）；还在 `>>>` 里敲了 Linux 命令，报一堆 `SyntaxError`
- **解法**：`exit()` 或 `Ctrl+D` 退出交互解释器；用 `python3 --version`（全拼，不易错）
- **经验**：`--version` 比 `-V` 好认；掉进 `>>>` 别慌，没破坏任何东西

### 坑 9：`python3` 找不到 / 版本不够
- **现象**：系统只有 Python 2.7；yum 源里 python3 是 3.7.9
- **根因**：项目代码用了 `int | None`、`list[...]` 等语法，**要求 Python 3.10+**
- **解法**：外网通 → 装 Miniconda（自带 Python 3.14.10）：
  ```bash
  cd /tmp
  curl -LO https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Linux-x86_64.sh
  bash Miniconda3-latest-Linux-x86_64.sh -b -p /opt/miniconda3
  /opt/miniconda3/bin/python3 --version
  ```
- **经验**：国产系统 yum 源 Python 普遍偏老，Miniconda 是最省事的高版本方案

### 坑 10：`./deploy/linux/setup.sh` 报 `权限不够`
- **根因**：zip 里的执行权限丢了，`chmod +x` 没做（跳过了手册第 4 步）
- **解法**：
  ```bash
  chmod +x /opt/taskhub/deploy/linux/*.sh
  sed -i 's/\r$//' /opt/taskhub/deploy/linux/*.sh   # 顺便去掉 Windows 回车符
  ```
- **经验**：Linux 脚本要先授权才能跑；从 Windows 倒过手的脚本要去 CRLF

### 坑 11：`IndentationError: unexpected indent` at `app/seed.py:355`（**代码 BUG**）
- **现象**：初始化数据库卡在 `[5/6]`，报第 355 行 `created = svc.materialize_due_tasks(db)` 意外缩进
- **根因**：源码里这两行多缩进了一级（前面没有 `if` 块）
- **解法**：本地源码已修正；服务器上临时修：
  ```bash
  sed -i '355,356s/^    //' /opt/taskhub/app/seed.py
  /opt/miniconda3/bin/python3 -m py_compile /opt/taskhub/app/seed.py && echo 语法OK
  ```
- **状态**：本地已修，以后打包不会再带这个 bug；服务器已用 sed 修复

### 坑 12（无害警告）：`SyntaxWarning: "\p" is an invalid escape sequence`
- **位置**：`app/services/restore_service.py:710`
- **影响**：只是警告，不影响运行；Python 未来版本会变错误
- **待办**：以后顺手把正则字符串改成 raw string（`r"...\p..."`

---

## 三、最终成功的部署命令（完整顺序）

```bash
# 0. 切 root
su -

# 1. 建目录 + 传包（本地 PowerShell 执行 scp，见坑 1/2/3）
mkdir -p /opt/taskhub

# 2. 解压
cd /opt/taskhub
unzip /tmp/任务管理系统_v0.12.0_Linux版_*.zip

# 3. 脚本授权 + 去 CRLF
chmod +x deploy/linux/*.sh
sed -i 's/\r$//' deploy/linux/*.sh

# 4. 装高版本 Python（Miniconda）
cd /tmp
curl -LO https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Linux-x86_64.sh
bash Miniconda3-latest-Linux-x86_64.sh -b -p /opt/miniconda3

# 5. 修 seed.py 缩进 bug（本次临时方案，新包已修）
sed -i '355,356s/^    //' /opt/taskhub/app/seed.py

# 6. 一键安装（建 venv + 装依赖 + 建库）
cd /opt/taskhub
./deploy/linux/setup.sh /opt/miniconda3/bin/python3

# 7. 注册开机自启 + 启动
./deploy/linux/install_service.sh

# 8. 验证
curl -i --noproxy "*" http://127.0.0.1:8020/healthz
```

---

## 四、成功标志（对照检查）

| 检查项 | 本次结果 |
|---|---|
| 一键安装 | `[完成] 安装完成` / `Setup finished.` |
| 数据库 | 事件 2 条、任务 18 条、周期定义 3 条，5 条周期实例 |
| 服务状态 | `Active: active (running)`，`Loaded: enabled`（开机自启） |
| 健康检测 | `HTTP/1.1 200 OK` + `{"ok":true,"app":"任务管理系统","version":"0.12.0"}` |
| 访问地址 | `http://192.168.36.128:8020` |

---

## 五、收尾待办（部署成功后要做）

1. **立刻改默认密码**：浏览器登录 `admin / admin123`，进后台改掉
2. **防火墙放行 8020**（浏览器访问不了时做）：
   - 麒麟/ CentOS：`firewall-cmd --permanent --add-port=8020/tcp && firewall-cmd --reload`
3. **修 `restore_service.py:710` 的 `\p` 转义警告**（不急）

---

## 六、经验小结

1. **先认清环境再动手**：发行版（yum/apt）、Python 版本、sudo 权限、外网通不通——四件事先查清，能避开一半坑
2. **分清终端**：PowerShell 用 Windows 路径，Git Bash 用 `/d/` 路径，混用必踩坑
3. **报错先定位再动手**：文件找不到 ≠ 软件没装；缩进错误 ≠ 环境问题。看清报错再对症下药
4. **中文输入法是隐形杀手**：Linux 终端里的英文命令和确认，一律先切英文输入法
5. **国产系统 Python 普遍偏老**：Miniconda 是绕开系统包管理器、快速上高版本 Python 的最省事办法
6. **"代码 BUG" 和 "环境问题" 要分开**：本次 `seed.py` 缩进是代码本身的 bug，本地已修，别当成部署环境问题瞎折腾

---

## 七、实战：第一次网页后台升级（2026-12-21，v0.14.0 → v0.16.0）

> 这次不用 SSH，全程浏览器操作。记录一次完整的网页升级流程 + 踩到的「版本不一致」坑。

### 7.1 升级怎么做的（正确流程，照抄）

1. 浏览器进 `http://服务器IP:8020` → 后台管理 → 系统运维
2. 「代码升级」卡片 → 选包 `任务管理系统_1220.1447.zip` → **上传并检查**
3. 确认页会显示：将写入的文件清单、被拒绝的项目（`实例部署相关.txt`、`升级日志_api_v1.txt` 这类文档，不在可升级范围，跳过是正常的）、升级备注框
4. 勾「执行升级」→ 执行前系统**自动**做两件事：
   - 打包当前代码到 `data/backups/code_时间_v旧版本.zip`（本次生成 `code_20261221_185509_v0.14.0.zip`）
   - 给数据库做快照 `task_before_upgrade_*.db`（只快照、不改库）
5. 升级完 → **必须手工重启服务**：`systemctl restart taskhub`，不重启等于没升级

### 7.2 坑 13：升级后「版本不一致」警告 —— 其实是没重启

- **现象**：升级完成后回系统运维页，「版本信息」显示当前版本 **0.16.0**，但下方红框警告：
  > 版本不一致：`_version.txt` 里是 0.16.0，但 `app\__init__.py` 里的 `__version__` 还是 0.14.0，请统一 `__init__.py` 后重新打包。
- **误判**：以为升级包打错了、`app/__init__.py` 没更新进去，想重新打包重传
- **真相**：包没问题（本地同批 3 个 0.16.0 包拆开验证，`__version__` 全是 0.16.0），磁盘上的 `app/__init__.py` 也确实被覆盖成 0.16.0 了。**根因是服务没重启**：
  - 页面「当前版本」走 `version_service.parse_version_file()` **实时读磁盘** `_VERSION.txt` → 显示 0.16.0
  - 警告里的 `__version__` 走 `from app import __version__` 读**进程内存** → 旧进程没重启，内存里还是启动时的 0.14.0
  - 两个值取自不同来源（磁盘 vs 内存），对不上就报警告
- **解法**：`systemctl restart taskhub`，内存重新加载 `__version__` → 0.16.0，警告消失，新代码才真正生效
- **验证**：`curl -i --noproxy "*" http://127.0.0.1:8020/healthz` 返回 `version 0.16.0`；回系统运维页红框消失
- **防再犯**：升级确认页最后一行就写着「执行完请立刻手工重启服务」——**升级 = 覆盖文件 + 重启服务，缺一不可**。这个警告本质是「没重启」的可视化信号，不是升级失败
- **备注**：警告文案「请统一 `__init__.py` 后重新打包」有误导性，容易让人以为包错了；实际绝大多数情况是没重启

### 7.3 坑 14：传错 Windows 包 + 命令行解压 + 没重启 → 页面 500

- **经过**：先网页升级时**传错了 Windows 包**（`任务管理系统_1220.1447.zip` 这类没标 Linux 的名字），随后又在命令行解压 Linux 包覆盖了一遍，且**没重启服务**。浏览器打不开，报 `Internal Server Error`。
- **日志证据**：`journalctl -u taskhub` 里
  ```
  File "/opt/taskhub/templates/base.html", line 234, in top-level template code
      {% block content %}{% endblock %}
  ```
  服务本身没崩（`healthz` 仍 200、`version 0.16.0`），是 Jinja2 模板渲染报错 → 500。
- **真相**：Windows 包和 Linux 包的**核心代码（`app/`/`templates/`/`static/`）完全一样**，都是同批 0.16.0，传错包不会让程序坏。真正病根是**两次覆盖 + 没重启**：第二次解压换了模板文件，Jinja2 模板会自动重载、`.py` 路由不会，进程内存里还是旧路由 → 新模板要的数据旧路由给不出来 → 渲染 500。跟坑 13 是同一个根子（没重启）。
- **解法**：`systemctl restart taskhub`，进程重新加载全部代码 → 页面恢复。浏览器再 Ctrl+F5 强刷清缓存。
- **验证**：`curl -i --noproxy "*" http://127.0.0.1:8020/` 返回 200 且是一大段 HTML（不是 `Internal Server Error`）。
- **防再犯**：
  1. **只走一条路**——网页后台升级 或 命令行解压，二选一，**绝不混用**
  2. 传包认准文件名带 **Linux + FULL**，别用没标平台、重命名的包
  3. 升级/解压后**必重启**

### 7.4 升级避坑要点

1. **优先全量包**：服务器从 0.12 起步时别拿增量包打在错基线上（历史教训：`main.py` 更新了、`tasks.py` 没更新 → `home_router` 找不到 → 服务崩溃）。增量包只带「上一版改过的文件」，基线对不上就会版本混装
2. **升级前自动备份**：系统会自己打包代码 + 快照数据库，出事可回滚；确认页上「将被拒绝的项目」跳过文档类文件是正常的
3. **升级后必重启**：唯一最容易忘、也最容易闹出「假警报」和 500 的一步
4. **数据库不用手工迁移**：`app/main.py` 启动时自动跑 `db_migrate.run_pending()`，重启那一下就自动迁移了；升级页面写的"需要手工迁移"是保守说法
5. **完整操作流程见**：`deploy/Linux离线升级操作卡.md`（照抄版）
