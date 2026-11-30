"""数据备份与恢复。

导出内容
--------
- ``dyops.db``：用 SQLite 官方 backup API 在线快照，任务运行中导出也不会拿到半个库。
  视频、评论、私信、养号记录、账号配置、系统设置全在这一个文件里。
- ``avatars/``：账号头像（几百 KB，换机后仍要显示）。
- ``manifest.json``：版本、时间、各表条数、账号清单。
- ``accounts.csv``：账号清单，换电脑后照着重建账号用（不含登录态）。

刻意不导出
----------
``release_signing_key.pem`` 是发布签名私钥，泄露等于把打包分发权交出去，永远不进备份；
``logs/`` 是运行日志，没有恢复价值。

换电脑的限制
------------
账号登录态（Cookie / storage_state）由 Windows DPAPI 加密，密钥绑定「当前机器 + 当前
Windows 用户」。换电脑后这些密文解不开，账号会显示失效、需要重新扫码登录。这不是缺陷，
是刻意的安全设计——想跨机可用只能明文存 Cookie，那等于把账号直接送人。
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

BACKUP_FORMAT = "dyops-backup"
BACKUP_VERSION = 1
DB_NAME = "dyops.db"

# 随库一起打包的附件目录（相对 data 目录）。
# 只带 avatars（账号头像，几百 KB）。
# profiles/ 与 chat-profiles/ 是 Chromium 的浏览器用户数据目录（Cache、ShaderCache、
# Crashpad、Local State），实测分别 922MB / 231MB，换电脑后会自动重建，且里面的
# Cookie 同样受 Chromium 自身加密绑定，带过去也解不开 —— 放进备份只会让包从 9MB
# 膨胀到 1GB，没有任何恢复价值。
EXTRA_DIRS = ("avatars",)

# 任何情况下都不写进备份的文件名。
EXCLUDE_FILES = {"release_signing_key.pem"}

COUNT_TABLES = (
    "accounts", "videos", "comments", "comment_queue",
    "private_message_targets", "private_message_attempts",
    "nurture_runs", "nurture_events", "auto_reply_records",
)


def _now_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _ro(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    return conn


def _counts(conn: sqlite3.Connection) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for table in COUNT_TABLES:
        try:
            out[table] = int(conn.execute("select count(*) from " + table).fetchone()[0])
        except sqlite3.Error:
            out[table] = -1
    return out


def current_counts(database_path: Path) -> Dict[str, int]:
    """只读当前各表条数，用于和上次备份的 manifest 对比出「新增多少」。

    与 ``_counts`` 的区别：这里直接读活动库、不做快照复制。只做计数，
    评论表实测 2.6 万行 count(*) 在毫秒级，不会拖慢界面刷新。
    """
    database_path = Path(database_path)
    if not database_path.is_file():
        return {}
    try:
        conn = _ro(sqlite3.connect(str(database_path)))
    except sqlite3.Error:
        return {}
    try:
        return _counts(conn)
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _account_rows(conn: sqlite3.Connection) -> List[Dict[str, str]]:
    """账号清单。只取能跨机恢复的字段，登录态列（encrypted_storage_state）不出库。"""
    rows: List[Dict[str, str]] = []
    try:
        cursor = conn.execute(
            "select display_name, nickname, uid, account_type, proxy, note, enabled "
            "from accounts order by rowid"
        )
    except sqlite3.Error:
        return rows
    for row in cursor:
        rows.append(
            {
                "display_name": str(row["display_name"] or ""),
                "nickname": str(row["nickname"] or ""),
                "uid": str(row["uid"] or ""),
                "account_type": str(row["account_type"] or ""),
                "proxy": str(row["proxy"] or ""),
                "note": str(row["note"] or ""),
                "enabled": str(row["enabled"]),
            }
        )
    return rows


def _accounts_csv(accounts: List[Dict[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["显示名", "昵称", "UID", "账号类型", "代理", "备注", "启用"])
    for item in accounts:
        writer.writerow([
            item.get("display_name", ""), item.get("nickname", ""), item.get("uid", ""),
            item.get("account_type", ""), item.get("proxy", ""), item.get("note", ""),
            item.get("enabled", ""),
        ])
    return buffer.getvalue()


def create_backup(
    database_path: Path,
    target_zip: Path,
    app_version: str = "",
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, object]:
    """导出备份到 target_zip，返回 manifest 内容。"""
    note = progress or (lambda _message: None)
    database_path = Path(database_path)
    target_zip = Path(target_zip)
    if not database_path.is_file():
        raise FileNotFoundError("数据库不存在：{}".format(database_path))
    data_dir = database_path.parent
    target_zip.parent.mkdir(parents=True, exist_ok=True)

    note("正在生成数据库快照…")
    # 先快照到临时文件：直接打包活动库可能拿到不一致的状态。
    snapshot = target_zip.with_name("_snapshot_{}.db".format(_now_tag()))
    source = sqlite3.connect(str(database_path))
    try:
        destination = sqlite3.connect(str(snapshot))
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()

    try:
        conn = _ro(sqlite3.connect(str(snapshot)))
        try:
            counts = _counts(conn)
            accounts = _account_rows(conn)
        finally:
            conn.close()

        manifest: Dict[str, object] = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "app_version": app_version,
            "database": DB_NAME,
            "counts": counts,
            "accounts": accounts,
            "login_state_restorable": False,
            "note": "账号登录态用 Windows DPAPI 加密，跨电脑无法解密，导入后需重新登录；"
                    "历史数据与全部配置不受影响。",
        }

        note("正在打包数据与附件…")
        with zipfile.ZipFile(target_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(snapshot, DB_NAME)
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.writestr("accounts.csv", _accounts_csv(accounts))
            for name in EXTRA_DIRS:
                folder = data_dir / name
                if not folder.is_dir():
                    continue
                for path in folder.rglob("*"):
                    if not path.is_file() or path.name in EXCLUDE_FILES:
                        continue
                    archive.write(path, "{}/{}".format(name, path.relative_to(folder).as_posix()))
    finally:
        try:
            snapshot.unlink()
        except OSError:
            pass
    return manifest


def read_manifest(zip_path: Path) -> Dict[str, object]:
    """只读备份的 manifest，用于导入前给用户确认内容。"""
    with zipfile.ZipFile(str(zip_path)) as archive:
        if "manifest.json" not in archive.namelist():
            raise ValueError("这不是本程序生成的备份（缺少 manifest.json）")
        return json.loads(archive.read("manifest.json").decode("utf-8"))


def _safe_member(name: str) -> bool:
    """挡住 zip 路径穿越（../ 或绝对路径），备份包也可能被人改过。"""
    if not name or name.endswith("/"):
        return False
    parts = Path(name).parts
    if any(part in ("..", "") for part in parts):
        return False
    return not Path(name).is_absolute()


def restore_backup(
    zip_path: Path,
    database_path: Path,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, object]:
    """从备份恢复数据库与附件；恢复前自动把当前库另存一份。"""
    note = progress or (lambda _message: None)
    zip_path = Path(zip_path)
    database_path = Path(database_path)
    data_dir = database_path.parent
    data_dir.mkdir(parents=True, exist_ok=True)

    manifest = read_manifest(zip_path)
    if str(manifest.get("format") or "") != BACKUP_FORMAT:
        raise ValueError("备份格式不匹配，无法导入")
    if int(manifest.get("version") or 0) > BACKUP_VERSION:
        raise ValueError("备份来自更新版本的程序，请先升级再导入")

    with zipfile.ZipFile(str(zip_path)) as archive:
        names = archive.namelist()
        if DB_NAME not in names:
            raise ValueError("备份里没有数据库文件，无法导入")

        # 先把旧库另存一份：用户导错备份时还能退回去。
        previous = ""
        if database_path.is_file():
            previous_path = database_path.with_name(
                "{}.bak_{}".format(DB_NAME, _now_tag())
            )
            note("正在备份当前数据库…")
            source = sqlite3.connect(str(database_path))
            try:
                destination = sqlite3.connect(str(previous_path))
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            finally:
                source.close()
            previous = str(previous_path)

        # 先解到临时文件再原子替换，解压中途出错也不会留下半个库。
        note("正在写入数据库…")
        staging = database_path.with_name(DB_NAME + ".restoring")
        with archive.open(DB_NAME) as source, open(staging, "wb") as target:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)
        os.replace(staging, database_path)
        # 换库后旧的 WAL 已经没有意义：留着会让 SQLite 拿旧 WAL 去配新库。
        for suffix in ("-wal", "-shm"):
            stale = database_path.with_name(database_path.name + suffix)
            try:
                if stale.is_file():
                    stale.unlink()
            except OSError:
                pass

        note("正在恢复头像与配置…")
        restored_files = 0
        for name in EXTRA_DIRS:
            prefix = name + "/"
            for member in names:
                if not member.startswith(prefix):
                    continue
                relative = member[len(prefix):]
                if not _safe_member(relative):
                    continue
                if Path(relative).name in EXCLUDE_FILES:
                    continue
                destination = data_dir / name / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, open(destination, "wb") as target:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
                restored_files += 1

    return {
        "manifest": manifest,
        "previous_database": previous,
        "restored_files": restored_files,
        "accounts": len(manifest.get("accounts") or []),
        "counts": manifest.get("counts") or {},
    }
