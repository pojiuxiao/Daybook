# Linux 安装详细教程（v0.14.0）

> 面向第一次在 Linux 上装这套系统的人。**每一步的命令都能直接复制粘贴**，照顺序做就行。
> 你只需要会三件事：在黑窗口里粘贴命令、按回车、看屏幕上的字。
> 全程大约 15～30 分钟（主要是等装依赖）。

---

## 写在最前：这份教程怎么读

- 看到代码块（灰色框）就是命令，**整段复制**、粘贴到服务器终端、回车。
- 看到「✅」表示这一步做完了该看到什么；看到「⚠️」表示这里最容易踩坑。
- 看不懂术语没关系，第一次出现的词我都用大白话解释了一遍。
- 中途报错别慌，直接跳到 **第十章「报错速查字典」** 找那句话。

---

## 第 0 章：先搞懂三件事（1 分钟）

动手之前，先把这三个问题弄明白，后面就不会懵：

**1. 我们到底在装什么？**
一个跑在服务器上的「任务管理系统网页」。装完之后，单位里的人用浏览器打开 `http://服务器IP:8020` 就能登记事件、拆解任务、办公归档。它不需要数据库服务（数据就存在一个文件里），也不需要联网运行。

**2. 装完长什么样？**
服务器上会多出一个 `/opt/taskhub` 文件夹，里面是程序；还有一个后台服务 `taskhub` 在悄悄跑着，服务器重启它也会自己起来。

**3. 数据放在哪？**
全在 `/opt/taskhub/data/` 这个文件夹里（台账库 `task.db` + 档案 + 备份）。**这个文件夹很重要，天天备份它就是保命。**

> 整件事的本质：**把程序文件放到服务器 → 装好运行环境 → 让它跑起来**。就这么简单。

---

## 第 1 章：开工前，先准备三样东西

| 要准备 | 举例 | 找谁要 |
|---|---|---|
| 服务器 IP 地址 | `192.168.1.50` | 运维 |
| 一个能登录的账号和密码 | `root` 或 `daybook` | 运维 |
| 安装包 | `任务管理系统_v0.14.0_Linux_FULL_日期.zip` | 维护者 |

**Linux 安装包长这样**：`任务管理系统_v0.14.0_Linux_FULL_20261208_0935.zip`

> ⚠️ **千万别拿 Windows 的包（`.rar` 或带 `Windows` 字样的 zip）往 Linux 上放**——里面全是 `.bat` 脚本，Linux 不认。认准文件名里带 **`Linux_FULL`** 的那个。

### 1.1 登录后先做两个自检

用 SSH 工具（FinalShell、Xshell、PuTTY 都行）登录服务器，**登录后第一件事，先粘这两条**：

```bash
# 自检一：看看是什么系统（麒麟/CentOS 会显示 yum 系的信息）
cat /etc/os-release
```

```bash
# 自检二：看看账号有没有管理员权限（输自己的密码）
sudo -v
```

- 第二条没报错 → 很好，往下走。
- 提示 `xxx 不在 sudoers 文件中` → 说明账号没有管理员权限，按下面办：

> - **有 root 密码** → 执行 `su -` 输 root 密码切到 root，后面照教程走（`sudo` 前缀留着也无害）。
> - **没有 root 密码** → 找运维执行 `usermod -aG wheel 你的账号`（麒麟/CentOS）或 `usermod -aG sudo 你的账号`（Ubuntu），然后**退出重新登录**才生效。
> - **运维不给权限** → 退路：把程序解压到自己家目录 `~/taskhub`，用 `./deploy/linux/run.sh` 启动。能用，但装不了开机自启，服务器重启后要手动再跑一次。

### 1.2 认清你的系统属于哪一派（很关键）

后面装软件要分两派，命令不一样：

| 系统 | 派别 | 装软件用 |
|---|---|---|
| 银河麒麟 / 统信 UOS / CentOS / RHEL | **yum 系** | `yum install -y 软件名` |
| Ubuntu / Debian | **apt 系** | `apt install -y 软件名` |

看第 1.1 步的输出，或者直接记：**国产系统（麒麟、统信）基本都是 yum 系**。教程里两种命令都给了，挑你那一派抄。

---

## 第 2 章：把安装包传到服务器

### 办法 A：WinSCP（推荐，不会命令行也能用）

1. 自己电脑上下载安装 WinSCP（免费）
2. 打开，填：文件协议 `SFTP`、主机名 `服务器IP`、用户名、密码 → 点「登录」
3. 左边是自己电脑，右边是服务器。右边进到 `/tmp` 目录
4. 把 `任务管理系统_v0.14.0_Linux_FULL_xxx.zip` 从左边**拖到右边**，等传完

### 办法 B：一行命令（开了 SSH 就能用）

在**自己电脑**的 **PowerShell** 里执行，把 IP 换成实际的：

```
scp "D:\你的路径\任务管理系统_v0.14.0_Linux_FULL_xxx.zip" root@192.168.1.50:/tmp/
```

回车后输密码，进度条跑完即可。

> ⚠️ **坑 1：如果你用的是 Git Bash（提示符长得像 `[daybook ~]$`），别照抄上面那条 Windows 路径。**
> Git Bash 会把路径里的 `D:` 当成「远程主机名」，报 `Could not resolve hostname d`——它跑去连一台叫 `d` 的机器了。
> 在 Git Bash 里改成**先切目录、再传纯文件名**（D 盘写作 `/d/`）：
>
> ```
> cd "/d/你的路径"
> scp "任务管理系统_v0.14.0_Linux_FULL_xxx.zip" root@192.168.1.50:/tmp/
> ```
> 若 `/d/` 不对，先执行 `ls /` 看看盘符挂在哪。

> ⚠️ **坑 2：文件名别手敲。** 日期敲错（比如把 `0935` 敲成 `0934`）会报 `No such file or directory`。长文件名一律复制粘贴，或直接用通配符 `*Linux_FULL*.zip`。

> ⚠️ **坑 3：首次连接弹出的 `yes/no` 敲不进去？** 多半是**中文输入法**拦截了英文 `yes`。切到英文输入法（任务栏显示「英」）再输。Linux 终端里的英文命令和确认，一律先切英文输入法。

完全不通 SSH 的话，用 U 盘拷给机房运维，让他放到服务器 `/tmp/` 下也行。

---

## 第 3 章：登录服务器并解压

继续在 SSH 终端里，逐条粘贴：

```bash
# 建一个专门的目录（全英文、无空格，别改成中文目录名）
sudo mkdir -p /opt/taskhub
cd /opt/taskhub

# 解压（通配符会自动匹配你传上去的那个 zip）
sudo unzip /tmp/任务管理系统_v0.14.0_Linux_FULL_*.zip
```

✅ **检查解压对不对**：执行 `ls`，应该能看到 `app`、`templates`、`static`、`deploy`、`requirements.txt`、`_VERSION.txt` 这些名字。

> ⚠️ 如果提示 `unzip: command not found`，先装解压工具再重跑上面的 unzip：
> ```bash
> # yum 系（麒麟/CentOS）
> sudo yum install -y unzip
> # apt 系（Ubuntu/Debian）
> sudo apt install -y unzip
> ```

> ⚠️ 如果提示 `unzip: cannot find or open ...zip`——**先别急着装软件**，用 `ls -l /tmp/*.zip` 看看文件到底传上来没有。十有八九是第 2 章没传成功。

> 💡 解压时可能看到 `deploy/ixyUxHXtXcQ4UM.md` 这种乱码文件名——**不用管**。那只是说明文档（Windows 用 GBK 打包、Linux 用 UTF-8 解压导致的），程序代码和脚本全是英文文件名，正常解压，不影响使用。

---

## 第 4 章：装 Python 3.10 或更新

这套系统要求 **Python 3.10 及以上**。先看看服务器自带的够不够：

```bash
python3 --version
```

> 💡 建议用全拼 `--version`，别用 `-V`（大写）。麒麟服务器上把 `-V` 敲成 `-v`（小写）会刷出满屏加载信息、还掉进 `>>>` 解释器——真掉进去了就输 `exit()` 回车退出，没破坏任何东西。

- 显示 `Python 3.10.x` 或更高 → **跳过这章**，直接去第 5 章。
- 提示找不到命令，或版本低于 3.10 → 按下面装。

### 路线 A：系统源里的 Python 够新（Ubuntu 新版本等）

```bash
# apt 系（Ubuntu/Debian）
sudo apt update && sudo apt install -y python3 python3-venv python3-pip
# yum 系（麒麟/CentOS）
sudo yum install -y python3 python3-pip
```

装完再 `python3 --version` 确认一次。

### 路线 B：系统 Python 太老（麒麟/统信/老 CentOS 常见）

> 麒麟服务器自带的多是 Python 2.7，yum 源里的 Python 3 往往只有 3.7——**都不够用**。这种国产系统最省事的办法是装 **Miniconda**（一个自带高版本 Python 的小工具，绕开老旧的 yum 源）。

```bash
cd /tmp
# 从清华镜像下载（国内快）
curl -LO https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Linux-x86_64.sh
# 静默安装到 /opt/miniconda3
bash Miniconda3-latest-Linux-x86_64.sh -b -p /opt/miniconda3
# 确认版本
/opt/miniconda3/bin/python3 --version
```

看到 `Python 3.1x.x` 就成了。**记住这个路径 `/opt/miniconda3/bin/python3`，第 6 章安装时要用。**

---

## 第 5 章：给脚本授权 + 做体检

安装包里的 `.sh` 脚本本来就带执行权限，但如果用 Windows 解压工具倒过手，权限可能丢了。补一下：

```bash
cd /opt/taskhub
chmod +x deploy/linux/*.sh

# 如果脚本曾在 Windows 记事本里编辑过，去掉 Windows 回车符（关键！否则报 bad interpreter）
sed -i 's/\r$//' deploy/linux/*.sh
```

然后做一次**只读体检**（不改任何东西）：

```bash
./deploy/linux/check_env.sh
```

✅ 最后显示 `Environment check PASSED` 就正常。

> 💡 屏幕上的中文提示里可能还残留 `.venv\Scripts\python.exe`、`run.bat` 这类 Windows 字样，那只是文档措辞没改干净，**不影响 Linux 运行**，按本教程的命令走就行。

---

## 第 6 章：一键安装（这一步会自动建数据库）

### 先测服务器能不能上网

```bash
curl -I -m 5 https://pypi.org/simple/
```

- 能看到 `HTTP/` 开头的行 → 能上网，走 **路线 A**
- 报错、超时、没反应 → 不能上网，走 **路线 B**

### 路线 A：能上网（最省事）

```bash
cd /opt/taskhub
./deploy/linux/setup.sh
```

**如果第 4 章装的是 Miniconda**（系统 `python3` 还是老的），要把路径带上：

```bash
./deploy/linux/setup.sh /opt/miniconda3/bin/python3
```

这一步会自动做完 6 件事：建虚拟环境 → 装依赖 → 生成 `.env`（随机会话密钥）→ 建数据库 → 建默认管理员 → 自检。看到 **`Setup finished.`** 就成了，中途等几分钟正常。

> 💡 **虚拟环境（.venv）是啥？** 就是给这套系统单独圈出来的一个 Python 小环境，依赖装在里面，不污染系统自带的 Python。以后看到 `.venv/bin/python` 就是指这个环境里的 Python。

### 路线 B：不能上网（内网常见，用离线依赖包）

> ⚠️ **Windows 上下载的依赖包装不到 Linux 上**（有编译型模块，平台不通用），必须是 Linux 版的 `.whl` 文件。

先在服务器上查两件事，把输出记下来：

```bash
python3 -V
uname -m
```

然后找维护者要对应版本的离线依赖包（把上面两条输出发给他）。拿到一堆 `.whl` 文件后：

```bash
cd /opt/taskhub
sudo mkdir -p deploy/wheels
# 把 .whl 文件放进 deploy/wheels/（WinSCP 拖进去，或 scp 传）
./deploy/linux/setup.sh
```

`setup.sh` 检测到 `deploy/wheels/` 里有 `.whl` 会**自动切到离线安装**，不用加任何参数。

> 💡 `deploy/wheels/` 故意不打进安装包（体积大），要单独传。

---

## 第 7 章：启动并验证

### 7.1 先临时启动（用来试，关掉窗口就停）

```bash
cd /opt/taskhub
./deploy/linux/run.sh
```

屏幕显示 `Local : http://127.0.0.1:8020` 就是起来了。**先别关这个窗口**，另开一个终端窗口做验证：

```bash
curl -i --noproxy "*" http://127.0.0.1:8020/healthz
```

✅ 看到 `200 OK` 和 `{"ok":true,"app":"任务管理系统","version":"0.14.0"}` 就成功了。

> 💡 命令里的 `--noproxy "*"` 很重要：有些服务器设了代理，不加这个参数 `curl` 本地地址也会走代理导致失败。

### 7.2 浏览器访问

在自己电脑上打开 `http://服务器IP:8020`，默认账号 **admin / admin123**。

> 🔴 **登录后第一件事：立刻改掉默认密码！** 默认账号是公开的，不改等于大门敞开。

### 7.3 访问不通？按顺序查这三条

```bash
# 1. 端口是不是真在听
ss -lntp | grep 8020
```

```bash
# 2. 防火墙放行 8020（二选一，按系统）
# yum 系（麒麟/CentOS）
sudo firewall-cmd --permanent --add-port=8020/tcp && sudo firewall-cmd --reload
# apt 系（Ubuntu/Debian）
sudo ufw allow 8020/tcp
```

```bash
# 3. 云服务器还要去控制台加「安全组入站规则」放行 TCP 8020
```

---

## 第 8 章：设成开机自启（正式使用必须做）

临时启动没问题后，回到那个窗口按 `Ctrl+C` 停掉，再执行：

```bash
cd /opt/taskhub
sudo ./deploy/linux/install_service.sh
```

这个脚本会自动生成 systemd 服务（用绝对路径、从 `.env` 读端口、去掉 CR 字符），然后设成开机自启并启动。看到 `Active: active (running)` 和 `Loaded: enabled` 就成了。

**服务名是 `taskhub`，以后常用这几条：**

| 想做什么 | 命令 |
|---|---|
| 看状态 | `systemctl status taskhub` |
| 重启（改完代码/配置必做） | `sudo systemctl restart taskhub` |
| 停止 | `sudo systemctl stop taskhub` |
| 看实时日志 | `journalctl -u taskhub -f` |
| 取消自启 | `sudo ./deploy/linux/uninstall_service.sh` |

> 💡 **装了开机自启，服务器重启就不用管了**——系统会自动把服务拉起来。

---

## 第 9 章：以后要做的事

| 事项 | 怎么做 |
|---|---|
| **备份数据**（最重要） | 停服务后把整个 `data/` 目录拷走即可（`task.db` + `archive/` + `backups/`）。也可以直接用系统后台「系统运维 → 一键备份」，文件名会自动带版本号 |
| **恢复数据** | 停服务 → 把现有 `data` 改名留底 → 备份里的 `task.db` 和 `archive/` 放回去 → 重启服务 |
| **升级代码** | 停服务 → 新包解开覆盖到 `/opt/taskhub`（**千万不要覆盖 `data/` 和 `.env`**）→ `sudo systemctl restart taskhub` |
| **改端口** | 编辑 `/opt/taskhub/.env` 里的 `PORT=`，改完 `sudo systemctl restart taskhub`，防火墙/安全组同步放行新端口 |
| **查版本** | `head -1 /opt/taskhub/_VERSION.txt`，或浏览器打开 `/healthz` 看 `version` 字段 |

---

## 第 10 章：报错速查字典

遇到报错，在这里找那句话，对症下药：

| 屏幕出现 | 原因 / 怎么办 |
|---|---|
| `Could not resolve hostname d` | Git Bash 里用了 Windows 的 `D:\` 路径 → 改用 `/d/...`，或先 `cd` 到目录只传文件名 |
| `No such file or directory`（传包时） | 文件名敲错了 → `ls` 核对，或用通配符 `*Linux_FULL*.zip` |
| SSH 的 `yes/no` 输不进去 | 中文输入法拦截 → 切英文输入法完整输入 `yes` |
| `不在 sudoers 文件中` | 账号没管理员权限 → 回第 1.1 步，用 `su -` 或找运维加组 |
| `sudo: apt: 找不到命令` | 麒麟是 yum 系没有 apt → 一律用 `yum install -y ...` |
| `unzip: cannot find or open ...zip` | 文件没传上来 → `ls -l /tmp/*.zip` 确认，别急着装 unzip |
| `python3 -V` 刷满屏信息 / 掉进 `>>>` | `-V` 敲成了 `-v` → 输 `exit()` 退出，改用 `--version` |
| `Python 3.10 or newer is required` | 系统 Python 太老 → 第 4 章装 Miniconda，安装时带上路径 |
| `bad interpreter: /bin/bash^M` | 脚本被 Windows 改成 CRLF 行尾 → `sed -i 's/\r$//' deploy/linux/*.sh` |
| `Permission denied`（跑脚本时） | 没执行权限 → `chmod +x deploy/linux/*.sh` |
| `No module named uvicorn` / `No usable Python environment found` | 没跑过安装 → 重跑 `./deploy/linux/setup.sh` |
| `Could not find a version that satisfies...` / pip 长时间卡住 | 没外网又没放离线包 → 走第 6 章路线 B |
| `Address already in use` | 8020 被占用 → `ss -lntp | grep 8020` 查是谁，或改 `.env` 的 `PORT` |
| 页面能开但样式错乱 | 浏览器缓存 → `Ctrl+F5` 强制刷新 |

**一条通用心法**：报错先分清是「环境问题」还是「代码问题」。文件找不到 ≠ 软件没装；命令敲错 ≠ 系统坏了。看清报错那句话再动手，别乱装一通。

---

## 第 11 章：安全提醒（服务器能上网时必看）

1. **立刻改掉 `admin / admin123`** —— 再说一遍，这是最重要的。
2. `.env` 里的 `SESSION_SECRET` 是安装时随机生成的，**别删、别外传、别提交到代码库**。
3. 防火墙/安全组**尽量只放行单位出口 IP**，别对全网 `0.0.0.0/0` 开放。
4. 有条件的话用 Nginx 反代 + HTTPS，让 8020 只监听 `127.0.0.1`。

---

## 附录：完整命令清单（照抄版）

> 麒麟 V10 / yum 系、能上网、用 Miniconda 装高版本 Python 的完整顺序。**已经理解每一步的可以直接照这个抄。**

```bash
# 0. 没管理员权限就先切 root
su -

# 1. 建目录（安装包已由本地 scp / WinSCP 传到 /tmp/）
mkdir -p /opt/taskhub

# 2. 解压
cd /opt/taskhub
unzip /tmp/任务管理系统_v0.14.0_Linux_FULL_*.zip

# 3. 脚本授权 + 去 Windows 回车符
chmod +x deploy/linux/*.sh
sed -i 's/\r$//' deploy/linux/*.sh

# 4. 装高版本 Python（系统 python3 已 ≥3.10 可跳过）
cd /tmp
curl -LO https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Linux-x86_64.sh
bash Miniconda3-latest-Linux-x86_64.sh -b -p /opt/miniconda3

# 5. 一键安装（带 Miniconda 路径）；看到 Setup finished. 即成功
cd /opt/taskhub
./deploy/linux/setup.sh /opt/miniconda3/bin/python3

# 6. 注册开机自启 + 启动
sudo ./deploy/linux/install_service.sh

# 7. 验证（看到 200 OK 即成功）
curl -i --noproxy "*" http://127.0.0.1:8020/healthz
```

然后浏览器打开 `http://服务器IP:8020`，用 `admin / admin123` 登录，**第一件事改密码**。搞定。

---

*文档对应系统版本：v0.14.0 ｜ 更多背景见 `Linux部署实战案例_麒麟V10.md`（12 个真实踩坑记录）与 `deploy/linux/README.md`（脚本速查）*
