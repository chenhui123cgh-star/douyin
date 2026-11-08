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


def main() -> int:
    try:
        _log("start executable=%s argv0=%s" % (sys.executable, sys.argv[0] if sys.argv else ""))
        target = os.path.join(APP_DIR, MARKER)
        if not os.path.exists(target):
            _extract()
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
