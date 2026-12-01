# Linux 服务器部署傻瓜手册

> 给不太熟 Linux 的人看。**每一步的命令都可以直接复制粘贴**，照顺序做即可。
> 全程只需要会三件事：在黑窗口里粘贴命令、按回车、看屏幕上的字。

---

## 一、先弄清这个包是什么

| | 说明 |
|---|---|
| 包名 | `任务管理系统_v0.12.0_Linux版_日期.zip` |
| 里面有什么 | 程序代码（`app/`、`templates/`、`static/`）、Linux 启动脚本（`deploy/linux/`）、依赖清单 |
| 里面**没有**什么 | 数据 `data/`、虚拟环境 `.venv/`、配置文件 `.env`、离线依赖包 `deploy/wheels/` |
| 为什么没有 | 这些是每台服务器各自的，第 5 步会自动生成。也方便以后升级时直接覆盖代码不丢数据 |

**不要拿 Windows 那个 `.rar` 包往 Linux 上放** —— 里面全是 `.bat` 脚本，Linux 不认。

---

## 二、开工前先问运维要三样东西

1. 服务器 **IP 地址**（例如 `192.168.1.50`）
2. 一个能登录的 **账号和密码**（要能 `sudo`，装软件要用）
3. 服务器 **能不能上外网**（不确定没关系，第 5 步有一条命令测）

> **登录后先验一下 sudo 能不能用**（输自己的密码）：
>
> ```bash
> sudo -v
> ```
>
> 如果提示 `xxx 不在 sudoers 文件中。此事将被报告。`，说明账号没有管理员权限，**后面每一步都会卡住**，先按下面办法处理：
>
> - **有 root 密码** → 执行 `su -` 输 root 密码切到 root，之后照手册走即可（手册里的 `sudo` 前缀留着也无害）
> - **没有 root 密码** → 找运维执行下面一条命令，把你加进管理员组，然后**退出 SSH 重新登录**才生效：
>   ```bash
>   # CentOS / RHEL / 麒麟 / 统信
>   usermod -aG wheel 你的账号
>   # Ubuntu / Debian
>   usermod -aG sudo 你的账号
>   ```
> - **运维不给权限** → 退路：把 zip 解压到自己的家目录 `~/taskhub`，端口保持 8020（普通用户可监听），用 `./deploy/linux/run.sh` 启动。能用，但**装不了开机自启服务**，服务器重启后要手动再跑一次。

---

## 三、第 1 步：把 zip 传到服务器

### 办法 A：WinSCP（推荐，不会命令行也能用）

1. 自己电脑下载安装 WinSCP（免费）
2. 打开，填：文件协议 `SFTP`、主机名 `服务器IP`、用户名、密码 → 点「登录」
3. 左边是你电脑，右边是服务器。右边进到 `/tmp` 目录
4. 把 `任务管理系统_v0.12.0_Linux版_xxx.zip` 从左边**拖到右边**，等传完

### 办法 B：一行命令（服务器上开了 SSH 就能用）

在**自己电脑**的 **PowerShell** 里执行，把 IP 换成实际的：

```
scp "D:\路径\任务管理系统_v0.12.0_Linux版_xxx.zip" root@192.168.1.50:/tmp/
```

回车后输密码，看到进度条跑完即可。

> ⚠️ **如果你开的是 Git Bash / MSYS（提示符长得像 `[daybook192 ~]$`），不要照抄上面那条 Windows 路径**：
> 路径里的 `D:` 会被 scp 当成「远程主机名」，于是报 `Could not resolve hostname d`，其实它去连一台叫 `d` 的机器了。
> 在 Git Bash 里改成**先切目录、再传纯文件名**（Git Bash 中 D 盘写作 `/d/`）：
>
> ```
> cd "/d/workspace/workbuddy/任务管理系统/dist"
> scp "任务管理系统_v0.12.0_Linux版_xxx.zip" root@192.168.1.50:/tmp/
> ```
>
> 若 `/d/` 不对，先执行 `ls /` 看看盘符挂在哪儿。

> 完全不通 SSH 的话，用 U 盘拷给机房运维，让他放到服务器 `/tmp/` 下也行。

---

## 四、第 2 步：登录服务器并解压

用 SSH 工具（如 FinalShell、Xshell、PuTTY，或 WinSCP 里「打开终端」）登录，然后逐条粘贴：

```bash
sudo mkdir -p /opt/taskhub
cd /opt/taskhub
sudo unzip /tmp/任务管理系统_v0.12.0_Linux版_*.zip
```

> 如果这里提示 `不在 sudoers 文件中`，**别往下走了**，回到「二、开工前」按里面的办法先解决 sudo 权限。

如果提示 `unzip: command not found`，先装解压工具：

```bash
# Ubuntu / Debian
sudo apt update && sudo apt install -y unzip
# CentOS / RHEL / 麒麟 / 统信（yum 系）
sudo yum install -y unzip
```

装完再执行一次 `sudo unzip /tmp/任务管理系统_v0.12.0_Linux版_*.zip`。

检查解压对不对：

```bash
ls
```

应该能看到 `app`、`templates`、`static`、`deploy`、`requirements.txt`、`_VERSION.txt` 这些。
**目录路径 `/opt/taskhub` 全是英文、没有空格，别改成中文目录名。**

---

## 五、第 3 步：装 Python 3.10 或更新

```bash
python3 -V
```

- 显示 `Python 3.10.x` 或更高 → **跳过这步**，直接去第 4 步
- 提示找不到命令，或版本低于 3.10 → 装：

```bash
# Ubuntu / Debian
sudo apt update && sudo apt install -y python3 python3-venv python3-pip
# CentOS / RHEL / 麒麟 / 统信（yum 系）
sudo yum install -y python3 python3-pip
```

装完再 `python3 -V` 确认一次。

---

## 六、第 4 步：给脚本授权并做一次体检

zip 里的 `.sh` 已经带了可执行权限，如果你用 Windows 解压工具倒过手、权限丢了，补一下：

```bash
cd /opt/taskhub
chmod +x deploy/linux/*.sh
```

**如果脚本曾在 Windows 记事本里编辑过**，先去掉可能带上的 Windows 回车符（这一步很关键，否则会报 `bad interpreter`）：

```bash
sed -i 's/\r$//' deploy/linux/*.sh
```

体检（只读，不改任何东西）：

```bash
./deploy/linux/check_env.sh
```

> 屏幕上的中文提示里可能还写着 `.venv\Scripts\python.exe`、`run.bat` 这类 Windows 字样，
> 那只是文档措辞没改干净，**不影响 Linux 运行**，按本手册的命令走就行。

---

## 七、第 5 步：一键安装（这一步会自动建库）

### 先测服务器能不能上网

```bash
curl -I -m 5 https://pypi.org/simple/
```

- **有输出、能看到 `HTTP/` 开头的行** → 能上网，走下面「路线 A」
- **报错、超时、没反应** → 不能上网，走「路线 B」

### 路线 A：能上网（最省事，一条命令）

```bash
cd /opt/taskhub
./deploy/linux/setup.sh
```

它会自动做完 6 件事：建虚拟环境 → 装依赖 → 生成 `.env`（随机会话密钥）→ 建数据库 → 建默认管理员 → 自检。
看到 `Setup finished.` 就成了，中途等几分钟是正常的。

### 路线 B：不能上网（内网常见，需要离线依赖包）

**注意：Windows 电脑上下载的依赖包装不到 Linux 上**（有编译型模块，平台不通用）。

先在服务器上查两件事，把输出记下来：

```bash
python3 -V
uname -m
```

然后用下面任一办法拿到 Linux 版依赖包：

| 办法 | 怎么做 |
|---|---|
| B1（最推荐） | 把上面两条命令的输出发给维护者，由他在开发机上按你的 Python 版本 / 架构下载好对应 `.whl`，你只负责传上去 |
| B2 | 找一台**能上网、且 Python 版本与服务器一致**的 Linux 机器，执行 `python3 -m pip download -r requirements.txt -d wheels --only-binary=:all:`，把生成的 `wheels` 目录整个拷走 |

拿到一堆 `.whl` 后，在服务器执行：

```bash
cd /opt/taskhub
sudo mkdir -p deploy/wheels
# 把 .whl 文件放进 deploy/wheels/ （WinSCP 拖进去，或 scp 传）
./deploy/linux/setup.sh
```

`setup.sh` 检测到 `deploy/wheels/` 里有 `.whl` 会**自动切到离线安装**，不用加任何参数。

> `deploy/wheels/` 故意不打进 zip（体积大），要单独传。

---

## 八、第 6 步：启动并验证

### 先临时启动（关掉窗口就停，用来试）

```bash
cd /opt/taskhub
./deploy/linux/run.sh
```

屏幕显示 `Local : http://127.0.0.1:8020` 就是起来了。
**另开一个终端窗口**，不要关上面那个，执行：

```bash
curl -i http://127.0.0.1:8020/healthz
```

看到 `200 OK` 即成功。

浏览器访问 `http://服务器IP:8020`，默认账号 **admin / admin123**，**登录后第一件事就改密码**。

### 访问不通时，按顺序查三条

```bash
# 1. 端口是不是真在听
ss -lntp | grep 8020
```

```bash
# 2. 防火墙放行（二选一，按系统）
sudo ufw allow 8020/tcp                                      # Ubuntu/Debian
sudo firewall-cmd --permanent --add-port=8020/tcp && sudo firewall-cmd --reload   # CentOS/RHEL
```

```bash
# 3. 云服务器还要去控制台加「安全组入站规则」：TCP 8020
```

---

## 九、第 7 步：设成开机自启（正式用就装）

确认临时启动没问题后，按 `Ctrl+C` 停掉，再执行：

```bash
cd /opt/taskhub
sudo ./deploy/linux/install_service.sh
```

服务名是 `taskhub`，以后常用命令：

| 想做什么 | 命令 |
|---|---|
| 看状态 | `systemctl status taskhub` |
| 重启（改完代码/配置必做） | `sudo systemctl restart taskhub` |
| 停止 | `sudo systemctl stop taskhub` |
| 看实时日志 | `journalctl -u taskhub -f` |
| 取消自启 | `sudo ./deploy/linux/uninstall_service.sh` |

---

## 十、以后要做的事

| 事项 | 怎么做 |
|---|---|
| **备份数据** | 停服务后把整个 `data/` 目录拷走即可（`task.db` + `archive/` + `backups/`） |
| **恢复数据** | 停服务 → `data` 改名留底 → 备份里的 `task.db` 和 `archive/` 放回去 → 重启 |
| **升级代码** | 停服务 → 把新 zip 解开覆盖到 `/opt/taskhub`（**不要覆盖 `data/` 和 `.env`**）→ `sudo systemctl restart taskhub` |
| **改端口** | 编辑 `/opt/taskhub/.env` 里的 `PORT=`，改完 `sudo systemctl restart taskhub`，防火墙/安全组同步放行新端口 |
| **查版本** | `cat /opt/taskhub/_VERSION.txt | head -1`，或浏览器打开 `/healthz` |

---

## 十一、报错速查

| 屏幕出现 | 原因 / 处理 |
|---|---|
| `bad interpreter: /usr/bin/env bash^M` | 脚本被 Windows 编辑器改成了 CRLF → 执行 `sed -i 's/\r$//' deploy/linux/*.sh` |
| `Permission denied` | 没执行权限 → `chmod +x deploy/linux/*.sh` |
| `No module named uvicorn` | 没跑过第 5 步 → 重跑 `./deploy/linux/setup.sh` |
| `No usable Python environment found` | 同上 |
| `Could not find a version that satisfies...` / 长时间卡在 pip | 服务器没外网且没放离线 `.whl` → 走路线 B |
| `Address already in use` | 8020 被占 → 改 `.env` 的 `PORT`，或 `ss -lntp | grep 8020` 查是谁 |
| `Python 3.10 or newer is required` | 系统 Python 太老 → 第 3 步；若装了多个版本，可指定：`./deploy/linux/setup.sh /usr/bin/python3.11` |
| 页面能开但样式错乱 | 浏览器缓存 → `Ctrl+F5` 强制刷新 |

---

## 十二、安全提醒（服务器在公网时必看）

1. **立刻改掉 `admin / admin123`**
2. `.env` 里的 `SESSION_SECRET` 是安装时随机生成的，别删、别外传、别提交到代码库
3. 安全组/防火墙尽量只放行单位出口 IP，别对全网 `0.0.0.0/0` 开放
4. 有条件的话用 Nginx 反代 + HTTPS，让 8020 只监听 `127.0.0.1`
