"""抖鲸私信助手 自解压启动器。

exe 尾部附加一个 zip（完整 run_app.dist 目录），首次运行解压到
%LOCALAPPDATA%\抖鲸私信助手\app，之后直接启动 run_app.exe。
"""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
import zipfile


APP_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"),
    "抖鲸私信助手",
    "app",
)
LOG = os.path.join(os.environ.get("TEMP") or ".", "dyops_launcher.log")
MARKER = "run_app.exe"
VERSION_MARKER = ".release_version"
# 载荷签名校验：make_sfx 打包时用私钥给 run_app.exe 的 sha256 签名，
# 这里用内置公钥验签；改包/换 exe 但没有私钥 → 验签失败，拒绝启动。
SIG_ENTRY = "_release.sig"
PAYLOAD_ENTRY = "run_app.exe"
PUBLIC_KEY_B64 = "R/GhqVBSnAiCUciQz1NqTnMJ72NWokT/EGQ+uEvvt/8="


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def _candidates() -> list:
    seen = []
    for value in (sys.executable, sys.argv[0] if sys.argv else "", getattr(sys, "orig_argv", [""])[0] if getattr(sys, "orig_argv", None) else ""):
        if not value:
            continue
        path = os.path.abspath(value)
        if path not in seen:
            seen.append(path)
    return seen


def _extract() -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    last_error = None
    for exe in _candidates():
        if not os.path.exists(exe):
            continue
        try:
            with zipfile.ZipFile(exe) as archive:
                archive.extractall(APP_DIR)
            _log("extracted from " + exe)
            return
        except (zipfile.BadZipFile, OSError) as error:
            last_error = error
            _log("bad zip %s: %s" % (exe, error))
    raise RuntimeError("no zip payload found: %s" % (last_error,))


def _payload_version(exe: str) -> str:
    """读 exe 尾部 zip 里的版本标记（不完整解压）。"""
    try:
        with zipfile.ZipFile(exe) as archive:
            return archive.read(VERSION_MARKER).decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001 - 旧包没有标记 / 读不到，按空处理
        return ""


def _installed_version() -> str:
    try:
        with open(os.path.join(APP_DIR, VERSION_MARKER), encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _verify_payload(exe: str) -> bool:
    """校验 exe 尾部 zip 里的载荷签名；失败返回 False（调用方拒绝启动）。"""
    try:
        import base64
        import hashlib

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception as error:  # noqa: BLE001 - 缺少密码库时按失败处理，不能放行
        _log("verify import failed: {}".format(error))
        return False
    try:
        with zipfile.ZipFile(exe) as archive:
            signature = archive.read(SIG_ENTRY)
            payload = archive.read(PAYLOAD_ENTRY)
    except KeyError as error:
        _log("signature missing: {}".format(error))
        return False
    except Exception as error:  # noqa: BLE001 - 读取失败同样拒绝
        _log("signature read failed: {}".format(error))
        return False
    try:
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64))
        public_key.verify(base64.b64decode(signature), hashlib.sha256(payload).digest())
        _log("payload signature ok")
        return True
    except Exception as error:  # noqa: BLE001 - 验签失败不放行
        _log("payload signature invalid: {}".format(error))
        return False


def _find_payload_exe() -> str:
    for exe in _candidates():
        if not os.path.exists(exe):
            continue
        try:
            with zipfile.ZipFile(exe):
                return exe
        except (zipfile.BadZipFile, OSError):
            continue
    return ""


def _app_running() -> bool:
    """app 目录里的主程序是否正在运行（升级时不能打断用户正在跑的任务）。"""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq run_app.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "run_app.exe" in (out.stdout or "")
    except Exception:  # noqa: BLE001 - 查不到就当没在跑
        return False


def _kill_orphan_browsers() -> None:
    """清理 app 目录下的孤儿 chrome 进程。

    上一版退出后 Playwright 的 chrome 子进程可能残留，占着 chrome.dll 让新版
    解压报 Permission denied（实测会卡成「双击没反应」）。按路径精确匹配，
    不误杀用户自己的浏览器。优先 wmic；Windows 11 已移除 wmic（实测 WinError 2），
    退回 PowerShell 按可执行文件路径过滤。
    """
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["wmic", "process", "where",
             "ExecutablePath like '%AppData%\\抖鲸私信助手\\app\\%'", "delete"],
            capture_output=True, timeout=25, creationflags=flag,
        )
        if result.returncode == 0:
            _log("orphan browsers cleaned (wmic)")
            return
        _log("wmic returned {}".format(result.returncode))
    except Exception as error:  # noqa: BLE001 - wmic 缺失就换 PowerShell
        _log("wmic unavailable: {}".format(error))
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.ExecutablePath -like '*\\app\\runtime\\browser\\*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=40, creationflags=flag,
        )
        _log("orphan browsers cleaned (powershell)")
    except Exception as error:  # noqa: BLE001 - 仍失败就交给解压失败的提示兜底
        _log("orphan cleanup failed: {}".format(error))


def _alert(title: str, message: str) -> None:
    """noconsole 启动器也要让用户看到提示，否则「双击没反应」无从排查。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    try:
        _log("start executable=%s argv0=%s" % (sys.executable, sys.argv[0] if sys.argv else ""))
        target = os.path.join(APP_DIR, MARKER)
        payload_exe = _find_payload_exe()
        if payload_exe and not _verify_payload(payload_exe):
            _log("refused: payload signature invalid")
            _alert(
                "文件校验失败",
                "安装包完整性校验未通过（文件可能被修改或损坏）。\n\n"
                "请从官方渠道重新下载完整安装包。\n\n"
                "详细日志：%TEMP%\\dyops_launcher.log",
            )
            return 4
        # 首次运行，或 payload 版本与已解压版本不一致 → 重新解压（升级）。
        # 解压只覆盖 payload 里的文件，data 目录不在 payload 里，自动保留。
        need_extract = not os.path.exists(target)
        if not need_extract and payload_exe:
            need_extract = _payload_version(payload_exe) != _installed_version()
        if need_extract:
            _log("extract needed (first=%s)" % (not os.path.exists(target)))
            # 旧版还在跑：不覆盖、不杀进程（杀进程会打断正在发的私信/采集）
            if _app_running():
                _log("refused: run_app.exe still running")
                _alert(
                    "程序正在运行",
                    "检测到旧版本还在运行。\n\n"
                    "请先用托盘菜单「退出程序」完全退出，再双击本文件更新。\n\n"
                    "你的账号数据、发送记录都不会丢失。",
                )
                return 2
            _kill_orphan_browsers()
            try:
                _extract()
            except Exception as error:  # noqa: BLE001 - 失败要让人看得见
                _log("extract failed: {}".format(error))
                _alert(
                    "更新失败",
                    "文件被占用，无法写入新版本。\n\n"
                    "请在任务管理器里确认没有 run_app.exe / chrome.exe 在跑后重试。\n\n"
                    "详细日志：%TEMP%\\dyops_launcher.log",
                )
                return 3
        if not os.path.exists(target):
            _log("missing target after extract")
            return 1
        subprocess.Popen([target], cwd=APP_DIR, close_fds=True)
        _log("launched " + target)
        return 0
    except Exception:  # noqa: BLE001
        _log(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
