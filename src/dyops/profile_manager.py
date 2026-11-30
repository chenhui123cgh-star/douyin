"""每账号浏览器环境：profile 目录、固定指纹种子、内核版本与 UA 派生。

为什么单独一个模块：浏览器内核版本号 / UA / profile 目录散落在 browser.py 里会互相
牵连，而设置页、启动参数、迁移脚本都要读同一份「当前内核是什么版本」。

当前落地范围（2026-10-29 实测后确认）：
- profile 目录按账号隔离，供后续「每账号一个持久 user-data-dir」使用；
- 指纹种子按账号固定，跨天一致；
- 内核版本与 UA 由真实 exe 派生，见 `executable_version` / `user_agent_for`。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
from typing import Dict, Optional

PROFILE_DIR_NAME = "AI客信通"


def profile_root() -> Path:
    """浏览器环境根目录：%LOCALAPPDATA%\\AI客信通\\profiles。

    旧版目录（抖鲸私信助手）由 launcher 首次启动时自动重命名迁移过来。
    """
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / PROFILE_DIR_NAME / "profiles"


def _query_version_string(path: Path) -> str:
    """读 PE 文件版本资源里的 FileVersion（Windows 专用）。

    Chrome 在 Windows 上不支持 `chrome.exe --version`，只能读版本资源。
    """
    size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return ""
    buffer = ctypes.create_string_buffer(size)
    if not ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, buffer):
        return ""
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()
    if not ctypes.windll.version.VerQueryValueW(
        buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
    ):
        return ""
    if not pointer or not length.value:
        return ""
    # VS_FIXEDFILEINFO：dwFileVersionMS / dwFileVersionLS 在偏移 8 / 12
    raw = ctypes.string_at(pointer, length.value)
    if len(raw) < 16:
        return ""
    ms = int.from_bytes(raw[8:12], "little")
    ls = int.from_bytes(raw[12:16], "little")
    parts = (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    if not any(parts):
        return ""
    return ".".join(str(value) for value in parts)


def executable_version(executable: Optional[Path]) -> str:
    """取浏览器 exe 的真实版本号（如 143.0.7499.4）；读不到返回空串。"""
    if not executable:
        return ""
    path = Path(executable)
    if not path.is_file():
        return ""
    try:
        version = _query_version_string(path)
    except Exception:
        version = ""
    if version:
        return version
    # 兜底：Chrome for Testing 的目录里带 `<version>.manifest`
    for manifest in path.parent.glob("*.manifest"):
        head = manifest.name.split(".")[0]
        if head.isdigit():
            return manifest.name[: -len(".manifest")]
    return ""


def ua_version(version: str, kind: str = "chrome") -> str:
    """UA 里该用的版本号。

    实测（2026-10-29）：真实 Chrome 的 UA 经过 UA Reduction，只有主版本，
    形如 `Chrome/143.0.0.0`；把 `143.0.7499.4` 整段写进 UA 反而和真实浏览器不一致。
    """
    major = (version or "").split(".")[0]
    if not major.isdigit():
        return ""
    return "{}.0.0.0".format(major)


def user_agent_for(executable: Optional[Path], kind: Optional[str] = None) -> str:
    """按真实内核版本拼 UA；Edge 内核才带 `Edg/` 后缀。"""
    from .config import browser_kind

    resolved_kind = kind or browser_kind(executable)
    version = ua_version(executable_version(executable), resolved_kind)
    if not version:
        return ""
    base = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/{v} Safari/537.36".format(v=version)
    )
    if resolved_kind == "edge":
        return base + " Edg/{v}".format(v=version)
    return base


class ProfileManager:
    """按账号管理浏览器环境目录与固定指纹种子。"""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else profile_root()

    # ------------------------------------------------------------------ 目录
    def profile_dir(self, account_id: str) -> Path:
        return self.root / self._safe_name(account_id)

    def user_data_dir(self, account_id: str) -> Path:
        return self.profile_dir(account_id) / "user-data"

    @staticmethod
    def _safe_name(account_id: str) -> str:
        cleaned = "".join(
            char for char in str(account_id) if char.isalnum() or char in ("-", "_")
        )
        return cleaned or "default"

    # ------------------------------------------------------------------ 指纹
    def fingerprint(self, account_id: str) -> Dict[str, object]:
        """读/建该账号的固定指纹档案；同一账号永远得到同一份结果。

        只放**真机常见且互相自洽**的组合，不做假值：
        - screen / viewport / device_scale_factor 是 Playwright context 参数，
          属于「环境配置」而不是 JS 伪造，改它不会和渲染结果矛盾；
        - hardware_concurrency / device_memory / languages 是元数据，由
          `fingerprint.init_script` 按档案注入，同样不影响渲染；
        - 刻意**不**伪造 canvas / WebGL / audio：这几项一旦和本机真实显卡、真实
          渲染结果对不上，就是比不伪装更明显的破绽；而且 canvas 噪声会让抖音的
          滑块验证码图和服务器端对不上，直接卡死验证流程。
        """
        path = self.profile_dir(account_id) / "fingerprint.json"
        if path.is_file():
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(stored, dict) and stored.get("screen"):
                    # 复制一份再 normalize：_normalize 是原地改的，直接比会永远相等
                    normalized = self._normalize(dict(stored))
                    if normalized != stored:
                        # 老档案补齐了新字段：写回磁盘，保证下次读到的是同一份
                        self._write(path, normalized)
                    return normalized
            except (OSError, ValueError):
                pass
        seed = int(
            hashlib.sha256(
                "{}|{}".format(account_id, os.environ.get("COMPUTERNAME", "local")).encode("utf-8")
            ).hexdigest()[:12],
            16,
        )
        rng = random.Random(seed)
        # (screen_w, screen_h, viewport_w, viewport_h, dpr)：整组取自真实笔记本/台式机
        presets = (
            (1920, 1080, 1536, 864, 1),
            (1920, 1080, 1440, 900, 1),
            (2560, 1440, 1920, 1080, 1),
            (1600, 900, 1366, 768, 1),
            (1536, 864, 1280, 720, 1.25),
        )
        screen_w, screen_h, viewport_w, viewport_h, dpr = rng.choice(presets)
        profile = {
            "seed": seed,
            "screen": [screen_w, screen_h],
            "viewport": [viewport_w, viewport_h],
            "device_scale_factor": dpr,
            "hardware_concurrency": rng.choice((4, 8, 12, 16)),
            "device_memory": rng.choice((4, 8)),
            "languages": ["zh-CN", "zh"],
            "timezone": "Asia/Shanghai",
            "platform": "Windows",
        }
        self._write(path, profile)
        return profile

    def device(self, account_id: str, browser_version: str = "") -> Dict[str, object]:
        """在指纹档案上叠加内核信息，得到完整「设备档案」。

        `ua_major` / `ua_version` 每次按当前内核重新算，不写死进 json：
        换内核版本时 UA 与 UA-CH 必须一起变，否则新内核配上旧 UA 立刻穿帮。
        """
        profile = dict(self.fingerprint(account_id))
        version = (browser_version or "").strip()
        if not version:
            profile.setdefault("ua_major", "")
            profile.setdefault("ua_version", "")
            return profile
        major = version.split(".")[0]
        profile["ua_major"] = major if major.isdigit() else ""
        profile["ua_version"] = version
        return profile

    @staticmethod
    def _write(path: Path, profile: Dict[str, object]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass


    @staticmethod
    def _normalize(profile: Dict[str, object]) -> Dict[str, object]:
        """兼容早期只有 seed/hardware_concurrency 的档案，补齐新字段。

        补齐同样走 seed 派生，保证「同一个账号无论哪天补齐，补出来的值都一样」——
        否则老账号第一次升级会看到 CPU/内存变化，等于换了台机器。
        """
        screen = profile.get("screen") or [1920, 1080]
        if not (isinstance(screen, (list, tuple)) and len(screen) == 2):
            screen = [1920, 1080]
        viewport = profile.get("viewport") or [1440, 900]
        if not (isinstance(viewport, (list, tuple)) and len(viewport) == 2):
            viewport = [1440, 900]
        # 兜底：viewport 不能超出 screen，否则一眼假
        viewport = [min(int(viewport[0]), int(screen[0])), min(int(viewport[1]), int(screen[1]))]
        profile["screen"] = [int(screen[0]), int(screen[1])]
        profile["viewport"] = viewport
        profile.setdefault("device_scale_factor", 1)

        seed = profile.get("seed")
        if not isinstance(seed, int):
            seed = 0
        fill_rng = random.Random(seed ^ 0x5F3759DF)
        if not profile.get("hardware_concurrency"):
            profile["hardware_concurrency"] = fill_rng.choice((4, 8, 12, 16))
        if not profile.get("device_memory"):
            profile["device_memory"] = fill_rng.choice((8, 16))
        if not profile.get("languages"):
            profile["languages"] = ["zh-CN", "zh"]
        profile.setdefault("timezone", "Asia/Shanghai")
        profile.setdefault("platform", "Windows")
        return profile

    def context_options(self, account_id: Optional[str]) -> Dict[str, object]:
        """把档案翻译成 Playwright `new_context()` 的环境参数。"""
        profile = self.fingerprint(account_id or "default")
        screen = profile["screen"]
        viewport = profile["viewport"]
        return {
            "viewport": {"width": int(viewport[0]), "height": int(viewport[1])},
            "screen": {"width": int(screen[0]), "height": int(screen[1])},
            "device_scale_factor": profile.get("device_scale_factor", 1),
        }

    # ------------------------------------------------------------------ 维护
    def reset(self, account_id: str) -> bool:
        """删掉该账号的浏览器环境目录；返回是否真的删了东西。"""
        target = self.profile_dir(account_id)
        if not target.exists():
            return False
        shutil.rmtree(target, ignore_errors=True)
        return True

    def existing_accounts(self) -> list:
        if not self.root.is_dir():
            return []
        return sorted(entry.name for entry in self.root.iterdir() if entry.is_dir())
