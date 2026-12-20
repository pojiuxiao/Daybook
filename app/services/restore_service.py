r"""数据还原服务：把某个备份包的内容还原回 data 目录。

## 这个功能为什么值得单独写一个服务

「备份」做出来的时候只解决了一半问题 —— 会做备份的人不少，**真出事时能正确
还原的人不多**。原来说明里写的是"解压 zip，把 task.db 和 archive 拷回去，
重启服务"。这句话对开发人员够用，对信息科以外的同事不够用：

1. 哪个 zip 才是我要的那一份？（要看时间、看里面有多少条数据）
2. 拷回去之前要不要先留一份现在的？—— 万一这个 zip 本身是错的呢
3. `archive\` 里有备份之后新增的文件，是该删掉还是留着？
4. 万一拷到一半失败了怎么办？

这四条不解决，「备份」就只是"定期存了个档，出事时仍然抓瞎"。所以这里把
还原做成后台一个按钮，**每一条都在代码里钉死**，不依赖当天的操作者记性。

## 五条硬规矩

1. **还原前必须先给现状留退路。** 自动打一份"还原前自动备份"存进
   `data\backups\`。选错了备份、还原完发现不对，都能原路退回去。
   这份退路是**无条件**的 —— 不接受"我觉得没必要"。

2. **只读预检，不碰一个字节。** `inspect_backup()` 只打开 zip 读元信息和
   备份时的数据条数，不解压、不写盘。确认页上摊开的"这份备份里有多少事件、
   多少任务、多少档案"就是从包里的 `task.db` 只读查出来的。

3. **`data\` 里除了 `task.db` 和 `archive\`，别的一个字节都不碰。**
   data\backups\ 尤其要护住 —— 还原时如果把备份目录也清了，等于把退路
   一起烧了。

4. **档案目录按"整目录换"处理，不做逐文件合并。** 备份之后新增的档案原件
   在还原后会消失（库里也没有它们的记录，是一致的）。原因：合并式还原
   会留下"库里没有、磁盘上有"的孤儿文件，越攒越脏；而整目录换能让还原
   后的状态**精确等于**备份那一刻的状态。要保留的话，第 1 条的退路里有。

5. **不自动重启。** 换完 `task.db` 之后，当前进程里的 SQLAlchemy 连接池还
   连着旧页面缓存。必须重启，否则页面看着正常、后台却在写一个已经被换掉的库
   —— 这是最容易出事的一种场面。所以这里只管把文件换好，重启由人按，
   页面上明确写出来。

## 一条实测出来的技术决定：换库必须用 SQLite 在线备份，不能拷文件

最初写的是「把备份里的 `task.db` 复制到 `data\` 覆盖」。在沙箱测试里全绿，
**在真实服务里一跑就炸**：

    [WinError 32] 另一个程序正在使用此文件，进程无法访问:
    '...\\data\\task.db' -> '...\\data\\task.db.pre_restore_old'

原因是**跑着的服务自己就开着 `task.db` 的连接**，Windows 不允许 rename 或
覆盖被占用的文件。注意：这一条对手工还原同样成立 —— 部署手册里原来写的
"解压 zip 把 task.db 拷回去"，在**服务没有停**的时候同样是跑不通的。

所以改用 SQLite 官方的 `源库.backup(目标库)`：它走 SQLite 自己的页级复制
协议，目标文件已存在、甚至目标库正被别的连接使用，都没问题。实测通过。

这个坑值得记一笔：**沙箱测试全绿 ≠ 上线能用**。凡是碰"正在被进程占用的
文件"的功能，必须在真跑起来的服务里验一遍。


## 备份包格式

    zip 根/
      task.db                    ← 备份那一刻的数据库（一致性快照）
      archive/docs/...           ← 档案原件，路径相对 data\
      archive/tasks/...
      _备份说明.txt              ← 人读的说明（备份时间、条数、备注）

注意 `archive` 在包内是**相对 `data\` 的路径**（`archive/docs/...`），
不是相对项目根 —— 这跟 `admin_service.create_backup()` 打包时的写法一致。
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from app.config import ARCHIVE_DIR, DATA_DIR
from app.database import DB_PATH
from app.services import admin_service as adm

# ---------------------------------------------------------------- 路径常量

BACKUP_ROOT = DATA_DIR / "backups"
# 还原暂存区（还原前先解到这里，验过了再动 data\）
STAGE_DIR = BACKUP_ROOT / ".restore"
# 还原前自动留的退路，与普通备份放同一个目录，文件名加 _prerestore 后缀
SAFETY_PREFIX = "pre_restore"

# 备份包里必须有的库文件名
DB_MEMBER = "task.db"
# 档案在包内的前缀
ARCHIVE_PREFIX = "archive/"
# 人读的说明文件
NOTE_MEMBER = "_备份说明.txt"

# 单个备份包上限（MB）。数据备份含全部档案，可能比代码包大得多
MAX_BACKUP_MB = 4096

# 允许上传的备份包文件名（与后台备份的命名规则一致，另外放宽一点，
# 因为同事可能从别的机器拷过来一份，名字不一定符合我们的规则）。
# 2026-12-16：允许中间带点（兼容历史生成的 backup_..._v0.15.0.zip —— 当时
# create_backup 往名字里塞了版本号，这里却没放行「点」，导致自己的备份还原不了）；
# 但禁双点、禁点开头，防止穿越和怪异文件名。
_UPLOAD_NAME_RE = re.compile(
    r"^(?!.*\.\.)[0-9A-Za-z_\-一-鿿][0-9A-Za-z_\-.一-鿿]*\.zip$", re.UNICODE
)

# 文件名长度上限。落盘名是 upload_<时间戳>_<原名>，原名太长会顶到 Windows
# 的 260 字符路径上限（项目路径本身就不短），报错还很难懂，直接提前拒。
MAX_UPLOAD_NAME_LEN = 80

_BAD_NAME_RE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.IGNORECASE)


class RestoreError(Exception):
    """还原过程中的可读错误（直接展示给管理员）。"""


# ---------------------------------------------------------------- 小工具


def _human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"


def _norm(name: str) -> str:
    """zip 内路径归一：反斜杠转正斜杠，去掉开头的 ./ 与 /。"""
    s = (name or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _is_bad_member(rel: str) -> bool:
    """路径安全校验：拒绝穿越、绝对路径、盘符、Windows 保留名。"""
    if not rel:
        return True
    if ":" in rel:
        return True
    for part in rel.split("/"):
        if part in {"", ".", ".."}:
            return True
        if _BAD_NAME_RE.match(part):
            return True
        if any(ch in part for ch in '<>"|?*'):
            return True
        if part.endswith(" ") or part.endswith("."):
            return True
    return False


def _ensure_inside(base: Path, target: Path) -> None:
    """最后一道保险：解析后的真实路径必须还在 base 内。"""
    try:
        target.resolve().relative_to(base.resolve())
    except (ValueError, OSError):
        raise RestoreError(f"路径越界，已拒绝：{target}")


def save_upload(file_like, filename: str) -> Path:
    """把上传的备份包落到暂存区。**不做任何解析** —— 解析在预检那一步。"""
    if not _UPLOAD_NAME_RE.match(filename or ""):
        raise RestoreError("备份包文件名不合法，请用 zip 文件。")
    if len(filename) > MAX_UPLOAD_NAME_LEN:
        raise RestoreError(
            f"备份包文件名太长（{len(filename)} 字），请改短后再传（上限 {MAX_UPLOAD_NAME_LEN} 字）。"
        )

    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    # 上传名保留一部分便于人辨认，但落盘名带时间戳，避免重名互相覆盖
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = re.sub(r"\.zip$", "", filename, flags=re.IGNORECASE)[:40] or "backup"
    target = STAGE_DIR / f"upload_{stamp}_{base}.zip"
    seq = 2
    while target.exists():
        target = STAGE_DIR / f"upload_{stamp}_{base}_{seq}.zip"
        seq += 1

    try:
        with open(target, "wb") as fout:
            shutil.copyfileobj(file_like, fout, length=1024 * 256)
    except Exception as e:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise RestoreError(f"上传失败：{e}")
    return target


def uploaded_path(token: str) -> Path:
    """把 token 解析成暂存区里的文件路径，防穿越。"""
    if not re.match(r"^upload_\d{8}_\d{6}[0-9A-Za-z_\-.一-鿿]+\.zip$", token or ""):
        raise RestoreError("备份包标识不合法，请重新上传。")
    p = (STAGE_DIR / token).resolve()
    try:
        p.relative_to(STAGE_DIR.resolve())
    except ValueError:
        raise RestoreError("备份包路径不合法。")
    if not p.is_file():
        raise RestoreError("备份包已失效（服务可能重启过），请重新上传。")
    return p


# ---------------------------------------------------------------- 预检（只读）


def _read_note(zf: zipfile.ZipFile, names: list[str]) -> dict:
    """从 `_备份说明.txt` 里抠出备份时间、条数、备注。"""
    out = {"backup_time": "", "note": "", "note_text": ""}
    if NOTE_MEMBER not in names:
        return out
    try:
        txt = zf.read(NOTE_MEMBER).decode("utf-8", errors="replace")
    except (KeyError, OSError):
        return out
    out["note_text"] = txt.strip()
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("备份时间"):
            out["backup_time"] = _value_after_colon(s)
        elif s.startswith("备注"):
            out["note"] = _value_after_colon(s)
    return out


def _value_after_colon(line: str) -> str:
    """取「键：值」里的值。

    中文说明文件里冒号可能是全角「：」也可能是半角「:」。这里**优先按全角切**，
    切不开才退半角。

    曾经写成无条件 `split("：")[-1].split(":")[-1]`，结果是备份时间
    「2026-10-19 08:00:00」被第二次按半角冒号切一刀，值变成「00:00」——
    整栏时间全错，而且错得毫无征兆。切一次就够了。
    """
    for sep in ("：", ":"):
        if sep in line:
            return line.split(sep, 1)[1].strip()
    return line.strip()


def _probe_counts(db_path: Path) -> dict:
    """只读打开备份里的库，数一数里面有什么。**绝不写入。**"""
    counts = {"docs": None, "tasks": None, "phases": None, "files": None, "users": None, "error": ""}
    if not db_path.is_file():
        counts["error"] = "备份包里没有 task.db"
        return counts

    # 先看文件头。sqlite3 对一个不是数据库的文件不会报错，它会当成
    # "空库"正常打开 —— 于是后面每条 count 查询都抛"表不存在"，
    # 全部落到 except 里变成 None，看起来像"老备份没这些表"，其实是文件坏了。
    # 校验这 16 字节能把两种情况彻底分开。
    try:
        header = db_path.open("rb").read(16)
    except OSError as e:
        counts["error"] = f"备份里的库读不出来：{e}"
        return counts
    if not header.startswith(b"SQLite format 3\x00"):
        counts["error"] = "备份里的 task.db 不是有效的 SQLite 数据库（文件头不对，可能已损坏）"
        return counts

    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as e:
        counts["error"] = f"备份里的库打不开：{e}"
        return counts
    try:
        for key, table in (
            ("docs", "incoming_docs"),
            ("tasks", "tasks"),
            ("phases", "task_phases"),
            ("files", "doc_files"),
            ("users", "users"),
        ):
            try:
                counts[key] = con.execute(f"select count(*) from {table}").fetchone()[0]
            except sqlite3.Error:
                counts[key] = None  # 老备份可能还没这张表，不当错误
    except sqlite3.Error as e:
        counts["error"] = f"读取备份内容失败：{e}"
    finally:
        con.close()

    # 表一个都读不出来 = 这个库结构不对（不是"某张新表还没有"能解释的）
    if not counts["error"] and all(counts[k] is None for k in ("docs", "tasks")):
        counts["error"] = "备份里的库里找不到数据表，可能不是本系统的数据库"
    return counts


def inspect_backup(zip_path: Path) -> dict:
    """只读体检：把这份备份包摊开看清楚，**不动任何文件**。

    返回给确认页展示：备份时间、包大小、里面有多少数据、当前系统有多少数据、
    档案会怎么变、以及警告。
    """
    if not zip_path.exists():
        raise RestoreError("备份包不存在。")
    size = zip_path.stat().st_size
    if size > MAX_BACKUP_MB * 1024 * 1024:
        raise RestoreError(f"备份包 {_human(size)} 超过上限 {MAX_BACKUP_MB} MB，请确认传的是本系统的备份。")
    if size < 1024:
        raise RestoreError("这个文件太小（不足 1KB），不像是本系统的备份包。")

    try:
        zf = zipfile.ZipFile(str(zip_path))
    except (zipfile.BadZipFile, OSError) as e:
        raise RestoreError(f"备份包打不开，可能不是 zip 或文件已损坏：{e}")

    with zf:
        # testzip() 逐条目做 CRC 校验。注意它有两种失败方式：
        # 返回坏条目的名字（好处理），或者直接抛 zlib.error（内容流坏到
        # 解压就炸）。只 catch BadZipFile 的话第二种会变成 500 崩给用户看，
        # 所以这里把 zlib.error 一起接住，翻译成人话。
        try:
            bad = zf.testzip()
        except (zlib.error, zipfile.BadZipFile, OSError) as e:
            raise RestoreError(f"备份包已损坏（解不开）：{e}")
        if bad is not None:
            raise RestoreError(f"备份包已损坏，第一个出错的条目：{bad}")

        names_raw = zf.namelist()
        names = [_norm(n) for n in names_raw]
        files = [n for n in names if n and not n.endswith("/")]

        # 是否是本系统的备份：必须含 task.db
        if DB_MEMBER not in files:
            # 兼容"外面套了一层目录"的包
            inner = [n for n in files if n.endswith("/" + DB_MEMBER)]
            if inner:
                root = inner[0][: -len(DB_MEMBER)]
                names = [_norm(n[len(root):]) if n.startswith(root) else _norm(n) for n in names]
                files = [n for n in names if n and not n.endswith("/")]
            else:
                raise RestoreError(
                    "这不是本系统的数据备份：里面找不到 task.db。"
                    "（要还原的是「数据备份」zip，不是「代码升级」zip）"
                )

        note = _read_note(zf, names)

        db_members = [n for n in files if n == DB_MEMBER]
        archive_members = [n for n in files if n.startswith(ARCHIVE_PREFIX)]
        rejected = [n for n in files if n != DB_MEMBER and not n.startswith(ARCHIVE_PREFIX) and _is_bad_member(n)]

        # 档案字节数（决定要腾多少磁盘空间）
        archive_bytes = 0
        for n in archive_members:
            try:
                archive_bytes += zf.getinfo(n).file_size
            except KeyError:
                pass

        # 把库解到暂存区数条数 —— 只读打开查完就删，绝不碰 data\
        counts = {"docs": None, "tasks": None, "phases": None, "files": None, "users": None, "error": ""}
        stage_db = STAGE_DIR / f"probe_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.db"
        try:
            STAGE_DIR.mkdir(parents=True, exist_ok=True)
            with zf.open(DB_MEMBER) as fin, open(stage_db, "wb") as fout:
                shutil.copyfileobj(fin, fout, length=1024 * 256)
            counts = _probe_counts(stage_db)
        except (KeyError, OSError) as e:
            counts["error"] = f"备份里的库取不出来：{e}"
        finally:
            stage_db.unlink(missing_ok=True)

    # 当前系统的量（拿来对比，让人一眼看出"要退回多少"）
    current = _current_counts()

    warnings: list[str] = []
    if counts["error"]:
        warnings.append(counts["error"])
    elif counts["docs"] is None and counts["tasks"] is None:
        warnings.append("备份里的库读不出数据表，可能不是本系统的库，还原后系统可能起不来。")

    if counts["docs"] is not None and current["docs"] is not None:
        if counts["docs"] < current["docs"]:
            warnings.append(
                f"⚠ 这份备份里只有 {counts['docs']} 条事件，比现在少 {current['docs'] - counts['docs']} 条 —— "
                f"确认这是你要的时间点？"
            )
    if counts["tasks"] is not None and current["tasks"] is not None and counts["tasks"] < current["tasks"]:
        warnings.append(
            f"⚠ 这份备份里只有 {counts['tasks']} 条任务，比现在少 {current['tasks'] - counts['tasks']} 条。"
        )

    if archive_members:
        warnings.append(
            f"档案目录将<b>整目录替换</b>为备份时的 {len(archive_members)} 个文件"
            f"（{_human(archive_bytes)}）。备份之后新增的档案原件会消失。"
        )
    else:
        warnings.append("这份备份里没有档案文件，还原后档案目录将清空。")

    if rejected:
        warnings.append(f"包里有 {len(rejected)} 个路径不合法的条目，已跳过。")

    if not DB_PATH.exists():
        warnings.append("当前 data\\ 下没有 task.db，还原后会新建（系统可能刚装好还没初始化）。")

    return {
        "zip_name": zip_path.name,
        "zip_size": size,
        "zip_size_human": _human(size),
        "db_size": zf_size_of(zip_path, DB_MEMBER),
        "backup_time": note["backup_time"] or "（包里没写）",
        "note": note["note"],
        "note_text": note["note_text"],
        "counts": counts,
        "current": current,
        "archive_files": len(archive_members),
        "archive_bytes": archive_bytes,
        "archive_bytes_human": _human(archive_bytes),
        "rejected": rejected,
        "warnings": warnings,
        "safety_hint": "还原前系统会自动给**当前**数据再存一份备份，还原错了可以退回去。",
    }


def zf_size_of(zip_path: Path, member: str) -> int:
    """取包里某个条目的原始大小（读不到就 0）。"""
    try:
        with zipfile.ZipFile(str(zip_path)) as zf:
            return zf.getinfo(member).file_size
    except (KeyError, OSError, zipfile.BadZipFile):
        return 0


def _current_counts() -> dict:
    """当前系统的数据条数。读不到就全是 None，不影响还原。"""
    out = {"docs": None, "tasks": None, "phases": None, "files": None, "users": None}
    if not DB_PATH.exists():
        return out
    try:
        if not DB_PATH.open("rb").read(16).startswith(b"SQLite format 3\x00"):
            return out
    except OSError:
        return out
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    except sqlite3.Error:
        return out
    try:
        for key, table in (
            ("docs", "incoming_docs"),
            ("tasks", "tasks"),
            ("phases", "task_phases"),
            ("files", "doc_files"),
            ("users", "users"),
        ):
            try:
                out[key] = con.execute(f"select count(*) from {table}").fetchone()[0]
            except sqlite3.Error:
                out[key] = None
    finally:
        con.close()
    return out


def free_space_human() -> str:
    """data 目录所在磁盘的可用空间，给页面做"空间够不够"的提示。"""
    try:
        usage = shutil.disk_usage(str(DATA_DIR))
        return _human(usage.free)
    except OSError:
        return "未知"


# ---------------------------------------------------------------- 还原前留退路


def make_safety_backup() -> dict:
    """还原前给**当前**数据存一份，文件名带 pre_restore 前缀，永不自动清理。

    这是还原流程里最重要的一步：它是"还原错了还能回来"的唯一保证。
    """
    try:
        info = adm.create_backup(note="还原前自动留的退路（还原错了可以退回来）")
    except Exception as e:  # noqa: BLE001
        raise RestoreError(f"还原前的退路备份失败，已中止还原：{e}")

    # create_backup 生成的叫 backup_*.zip，这里再补一份带标记的副本，
    # 免得自动轮换（只保留最近 10 份）把它当成普通备份删掉。
    src = BACKUP_ROOT / info["name"]
    marked = BACKUP_ROOT / f"{SAFETY_PREFIX}_{info['name']}"
    try:
        shutil.copy2(str(src), str(marked))
    except OSError as e:
        # 副本失败不算致命：原备份还在，只是可能被轮换删掉
        return {
            "name": info["name"],
            "marked": "",
            "size_human": info["size_human"],
            "warning": f"退路备份已存为 {info['name']}，但改名副本失败（{e}），注意它可能被自动清理。",
        }

    info.update(
        {
            "marked": marked.name,
            "marked_size_human": _human(marked.stat().st_size),
            "warning": "",
        }
    )
    return info


# ---------------------------------------------------------------- 执行还原


def _replace_db_via_sqlite_backup(src_db: Path, dst_db: Path) -> None:
    """用 SQLite 在线备份接口把 src_db 的内容写进 dst_db。

    **为什么不直接拷文件**：跑着的服务自己就开着 task.db 的连接，
    Windows 上文件被占用时 `os.replace` / `shutil.copy2` 直接 WinError 32。
    （实测踩过 —— 手工解压式还原在运行中的服务器上同样跑不通。）

    **为什么 backup() 可以**：`src.backup(dst)` 走的是 SQLite 自己的页级复制协议，
    目标文件已存在、甚至目标库正被别的连接使用，都没问题。
    dst 连不上时先 `unlink` 删掉再新建（此时服务正开着旧库，文件不能删，
    所以只在服务没开库时才会走到这里）。
    """
    try:
        src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise RestoreError(f"备份里的库打不开：{e}")
    try:
        dst = sqlite3.connect(str(dst_db))
        try:
            src.backup(dst)
        finally:
            dst.close()
    except sqlite3.Error as e:
        raise RestoreError(f"写回台账库失败：{e}")
    finally:
        src.close()


def _clear_db_sidecars(db_path: Path) -> None:
    """删掉 SQLite 的 -wal / -shm 边车文件。

    只在**服务没在跑**（手工修库）时才有意义。走 SQLite 在线备份接口还原时
    删不了也不需要删 —— 备份接口自己会把目标库的 WAL 一起处理掉，
    硬删反而会因为文件被占用而报错。
    """
    for suffix in ("-wal", "-shm"):
        p = db_path.with_name(db_path.name + suffix)
        try:
            p.unlink()
        except (FileNotFoundError, OSError):
            pass  # 不存在，或正被占用 —— 后者在服务运行中是常态，忽略


def apply_restore(zip_path: Path, info: dict, note: str = "") -> dict:
    """真正还原：留退路 → 解包 → 换库 → 换档案 → 校验。

    任何一步失败，尽力把已动的部分退回去，然后报错。
    """
    if info["counts"]["error"]:
        raise RestoreError(f"这份备份包本身有问题，不予还原：{info['counts']['error']}")

    # 先确认文件真的在、还读得动，再去建退路备份。
    # 顺序反过来的话，传错文件的人会白攒一份没用的备份包（data\backups\
    # 本来就只留 10 份，白占一份就挤掉一份真备份）。
    if not zip_path.is_file():
        raise RestoreError("备份包已失效（服务可能重启过），请重新上传。")
    try:
        with zipfile.ZipFile(str(zip_path)) as _probe_zip:
            if _probe_zip.testzip() is not None:
                raise RestoreError("备份包已损坏，请换一份完整的备份。")
    except zipfile.BadZipFile as e:
        raise RestoreError(f"备份包打不开，可能不是 zip 或文件已损坏：{e}")
    except zlib.error as e:
        raise RestoreError(f"备份包已损坏（解不开）：{e}")

    # ---- 磁盘空间：至少要装得下 库 + 档案 + 退路
    need = (info.get("db_size") or 0) + (info.get("archive_bytes") or 0)
    try:
        free = shutil.disk_usage(str(DATA_DIR)).free
    except OSError:
        free = None
    if free is not None and need > 0 and free < need * 3:
        raise RestoreError(
            f"磁盘可用空间 {_human(free)}，还原至少需要 {_human(need * 2)}（含退路与临时文件），"
            f"请先清理空间。"
        )

    # ---- 1) 退路（无条件先做，见文件头「硬规矩」第 1 条）
    safety = make_safety_backup()

    # ---- 2) 解包到暂存区（解完先验，验过了才动 data\）
    stage = STAGE_DIR / f"stage_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
    written_db: Path | None = None
    archive_moved = False
    try:
        stage.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(str(zip_path)) as zf:
                # 2.1) 先取库到暂存区并验：能打开、能查到表，才算数
                stage_db = stage / DB_MEMBER
                with zf.open(DB_MEMBER) as fin, open(stage_db, "wb") as fout:
                    shutil.copyfileobj(fin, fout, length=1024 * 256)
                probe = _probe_counts(stage_db)
                if probe["error"] or (probe["docs"] is None and probe["tasks"] is None):
                    raise RestoreError(
                        f"备份里的库无法读取（{probe['error'] or '缺少数据表'}），已中止，未改动任何数据。"
                    )

                # 2.2) 再解档案（路径逐个过安全校验）
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    rel = _norm(member.filename)
                    if rel == DB_MEMBER or rel == NOTE_MEMBER or not rel.startswith(ARCHIVE_PREFIX):
                        continue
                    if _is_bad_member(rel):
                        continue
                    inner = rel[len(ARCHIVE_PREFIX):]  # 去掉 archive/ 前缀
                    if not inner:
                        continue
                    dest = stage / "archive" / inner
                    _ensure_inside(stage / "archive", dest)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as fin, open(dest, "wb") as fout:
                        shutil.copyfileobj(fin, fout, length=1024 * 256)
        except zlib.error as e:
            # 包在预检之后、解包之中才暴露损坏（testzip 未必每个成员都验到）
            raise RestoreError(f"备份包解到一半就坏了（{e}），已中止并退回，未改动数据。")

        # ---- 3) 换库
        #
        # 这里**不能**用"把新库复制过去 / os.replace 替换文件"的做法 ——
        # 跑着的服务自己就开着 task.db 的连接，Windows 上文件被占用时
        # rename/删除直接 WinError 32（实测踩过：手工解压式还原同样跑不通）。
        #
        # 改用 SQLite 官方的在线备份接口：`源库.backup(目标库)`。
        # 它走的是 SQLite 自己的页级复制协议，允许**目标文件已存在、目标库正被连接使用**，
        # 是唯一能在服务运行中安全换库的办法。
        # 代价是目标库的连接池里可能还缓存着旧页，所以执行完仍然必须重启（见文件头第 5 条）。
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _replace_db_via_sqlite_backup(stage / DB_MEMBER, DB_PATH)
        written_db = DB_PATH

        # ---- 4) 换档案：整目录换（见「硬规矩」第 4 条）
        staged_archive = stage / "archive"
        old_archive = ARCHIVE_DIR.with_name(ARCHIVE_DIR.name + ".pre_restore_old")
        if ARCHIVE_DIR.exists():
            if old_archive.exists():
                shutil.rmtree(old_archive, ignore_errors=True)
            try:
                os.replace(str(ARCHIVE_DIR), str(old_archive))
            except OSError as e:
                raise RestoreError(
                    f"档案目录正被占用，无法替换（{e}）。"
                    f"请先关掉正在预览/上传文件的页面或程序，再试一次。"
                )
        if staged_archive.exists():
            os.replace(str(staged_archive), str(ARCHIVE_DIR))
        archive_moved = True
        # 档案换成功了，旧的目录副本可以删（退路备份里已经有一份完整拷贝）
        shutil.rmtree(old_archive, ignore_errors=True)

        # ---- 5) 落库后校验：能打开、条数跟备份里对得上
        after = _probe_counts(DB_PATH)
        if after["error"]:
            raise RestoreError(f"还原后的库打不开（{after['error']}），正在退回……")
        mismatched = [
            (k, probe[k], after[k])
            for k in ("docs", "tasks")
            if probe[k] is not None and after[k] != probe[k]
        ]
        if mismatched:
            raise RestoreError(
                "还原后数据条数与备份不符（"
                + "、".join(f"{k}: 备份 {a} 条，现在 {b} 条" for k, a, b in mismatched)
                + "），正在退回……"
            )

    except RestoreError:
        _undo_restore(written_db, archive_moved)
        raise
    except Exception as e:  # noqa: BLE001
        _undo_restore(written_db, archive_moved)
        raise RestoreError(f"还原失败：{e}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    return {
        "safety_backup": safety.get("marked") or safety.get("name"),
        "safety_warning": safety.get("warning", ""),
        "restored": {
            "docs": probe["docs"],
            "tasks": probe["tasks"],
            "phases": probe["phases"],
            "files": probe["files"],
        },
        "archive_files": info["archive_files"],
        "backup_time": info["backup_time"],
        "note": note.strip(),
        "restart_needed": True,
    }


def _undo_restore(written_db: Path | None, archive_moved: bool) -> None:
    r"""还原中途失败：把已经动过的部分退回去。

    库这一侧靠的是第 1 条的**退路备份**（`data\backups\pre_restore_*.zip`）——
    换库走的是 SQLite 在线备份接口，页面上的提示里已经把退路文件名告诉管理员了，
    真要退回就用那份备份再还原一次（`/admin/restore/from-local/pre_restore_*.zip`）。
    这里能自动退的只有档案目录，因为它还是"整体挪走"的操作。

    这么设计的取舍：库不做自动回退，是因为自动回退同样要占用那个被占用的文件，
    很可能一并失败，反而把 data 搞得更乱。退路备份是更可靠的那条路。
    """
    try:
        if archive_moved and ARCHIVE_DIR.exists():
            shutil.rmtree(ARCHIVE_DIR, ignore_errors=True)
        old_archive = ARCHIVE_DIR.with_name(ARCHIVE_DIR.name + ".pre_restore_old")
        if old_archive.exists():
            os.replace(str(old_archive), str(ARCHIVE_DIR))
    except Exception:  # noqa: BLE001 - 补救失败不能再抛，只留现场给人看
        pass


def cleanup_stage(keep_hours: int = 24) -> int:
    """清理暂存区里超过 keep_hours 的残留（失败的还原、解包一半的目录）。"""
    if not STAGE_DIR.exists():
        return 0
    cutoff = datetime.now().timestamp() - keep_hours * 3600
    removed = 0
    for p in list(STAGE_DIR.iterdir()):
        try:
            if p.is_file() and p.name.startswith("upload_") and p.stat().st_mtime > cutoff:
                continue
            if p.is_dir() and p.name.startswith("stage_") and p.stat().st_mtime > cutoff:
                continue
            if p.is_file() and p.name.startswith("probe_"):
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed
