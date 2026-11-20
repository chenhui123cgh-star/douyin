"""Kauth 网络验证客户端封装。

依赖官方 SDK 文件 ``kauth.py`` 与 ``httpResp.py``，放到本目录即可生效。
若 SDK 缺失，会给出明确提示而不是直接崩溃。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig, is_frozen


VIDEO_TICKET_FUNCTION = "dyops_video_ticket_v1"
COMMENT_TICKET_FUNCTION = "dyops_comment_ticket_v1"
MESSAGE_TICKET_FUNCTION = "dyops_message_ticket_v1"
NURTURE_TICKET_FUNCTION = "dyops_nurture_ticket_v1"

# 关键选择器的远程下发函数（后台「远程函数」建，开启校验登录）。
SELECTOR_FUNCTION = "dyops_selectors_v1"
# 票据服务端签发/校验（远程函数，盐只在服务端）
TICKET_FUNCTION = "dyops_ticket_v1"

# 启动闸门用的两个远程变量（后台「远程变量」里建，保持“校验登录”开启）。
MIN_VERSION_VAR = "dyops.min_version"
KILL_SWITCH_VAR = "dyops.kill_switch"

_LOG = logging.getLogger("dyops.auth")


def _ver_tuple(value: Any) -> tuple:
    """把 1.0.2 这类版本号转成可比较的元组；解析不了的部分按 0 处理。"""
    parts = []
    for chunk in str(value or "").strip().split("."):
        try:
            parts.append(int(chunk))
        except (TypeError, ValueError):
            parts.append(0)
    return tuple(parts)


def _version_lt(left: Any, right: Any) -> bool:
    """按「补 0 到同长」比较版本号，1.0.2 与 1.0.2.0 视为相同。"""
    a, b = _ver_tuple(left), _ver_tuple(right)
    size = max(len(a), len(b))
    return a + (0,) * (size - len(a)) < b + (0,) * (size - len(b))


def _as_bool(value: Any) -> bool:
    """后台字段可能是 bool / dict / "true" 字符串，统一按“明确为真”处理。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        for key in ("enabled", "force", "value", "status"):
            if key in value:
                return _as_bool(value[key])
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enable", "enabled")
    return False


def _latest_version(detail: Any) -> str:
    """程序详情里的 currentVersion 可能是 dict，也可能是字符串。"""
    if isinstance(detail, dict):
        return str(detail.get("versionName") or detail.get("versionNumber") or "").strip()
    return str(detail or "").strip()


def evaluate_startup_gate(
    policy: dict,
    local_version: str,
    frozen: Optional[bool] = None,
) -> tuple:
    """判断当前版本能不能继续用。返回 (allowed, reason)。

    只对打包产物生效：源码运行不拦截，避免开发时被后台开关挡住。
    远程读不到（值为空）一律放行，保证后台没配置时不影响使用。
    """
    if frozen is None:
        frozen = is_frozen()
    if not frozen:
        return True, ""

    # kill_switch 是「开启即熔断」：只有显式为真（1/true/yes/on/enable）才拦截。
    # 以前用 `kill in _KILL_VALUES` 判断，等于 off/0/false 反而拦截所有人、
    # 后台想开熔断填 1 却不生效，语义完全反了。
    if _as_bool(policy.get("kill_switch")):
        return False, "服务端已暂停本程序使用，请稍后再试。"

    min_version = str(policy.get("min_version") or "").strip()
    if min_version and _version_lt(local_version, min_version):
        return False, "当前版本已停用，请更新到最新版本后再使用。"

    latest = str(policy.get("latest_version") or "").strip()
    if _as_bool(policy.get("force_update")) and latest:
        if _version_lt(local_version, latest):
            return False, "当前版本已停用，请更新到最新版本后再使用。"

    return True, ""


def _machine_guid() -> str:
    """Windows 安装时生成的机器 GUID：重装系统才变，换网卡/改主机名不变。"""
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value or "").strip()
    except Exception:  # noqa: BLE001 - 读不到就走兜底
        return ""


def _generate_device_id() -> str:
    """稳定的设备 ID：优先机器 GUID，取不到再用 MAC + 主机名兜底。

    主因子与主机名、网卡、处理器无关，换硬件/改主机名不会掉绑；
    只有重装系统才会变，这是可接受的代价。
    """
    seed = _machine_guid()
    if not seed:
        mac = ":".join(
            "{:02x}".format((uuid.getnode() >> shift) & 0xFF)
            for shift in range(40, -8, -8)
        )
        seed = "|".join(
            part for part in (mac, platform.node(), platform.system()) if part
        )
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


@dataclass
class AuthSession:
    """验证成功后的会话信息。"""

    success: bool
    user_id: str = ""
    nick_name: str = ""
    expire_time: str = ""
    remain_count: Any = None
    server_type: str = ""
    message: str = ""


class KauthClient:
    """对官方 Kauth SDK 的薄封装，统一返回 AuthSession。"""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._sdk: Any = None
        self._last_error: str = ""
        self.current_username: str = ""
        # 卡密/试用登录拿不到登录名，用服务端返回的 userId 兜底。
        self.current_user_id: str = ""

    # ------------------------------------------------------------------ init
    def available(self) -> bool:
        """SDK 是否就绪（文件存在 + 配置齐全）。"""
        if self._sdk is not None:
            return True
        if not (self._config.kauth_program_id and self._config.kauth_program_secret):
            self._last_error = "授权服务配置异常，请重新安装程序后再试。"
            return False
        try:
            from .kauth import Kauth  # type: ignore
        except Exception as exc:  # noqa: BLE001
            self._last_error = "未找到官方 SDK（kauth.py）：{}".format(exc)
            return False
        self._sdk = Kauth(
            apiDomain=self._config.kauth_api_domain,
            merchantPublicKey=self._config.kauth_merchant_public_key,
            programId=self._config.kauth_program_id,
            programSecret=self._config.kauth_program_secret,
            signType=getattr(self._config, "kauth_sign_type", "RSA_SHA256_V2") or "RSA_SHA256_V2",
            deviceId=_generate_device_id(),
        )
        return True

    @property
    def last_error(self) -> str:
        return self._last_error

    # ------------------------------------------------------- 运行期授权凭据
    def session_token(self) -> str:
        """当前会话令牌；未登录返回空串。"""
        return str(getattr(self._sdk, "token", "") or "")

    def device_id(self) -> str:
        return _generate_device_id()

    def access_guard(self, ttl_hours: float = 6.0) -> Optional[Any]:
        """登录成功后签发的运行期凭据；未登录返回 None。"""
        from .access import AccessGuard

        return AccessGuard.issue(
            user_id=self.current_username or "",
            device_id=self.device_id(),
            token=self.session_token(),
            probe=self.session_token,
            ttl=float(ttl_hours) * 3600,
        )

    # ------------------------------------------------------ 远程变量（仅密钥）
    # 只保留一条用途：页面定位数据的解密密钥 dyops.key。
    # 策略 / 计数 / 准入三件套已于 2026-11-03 移除，见 docs/远程能力配置说明.md。
    def remote_var(self, key: str) -> Optional[str]:
        """读远程变量。失败返回 None，成功返回字符串（可能是空串）。

        getRemoteVar 有服务端缓存：后台改了值，客户端要等缓存过期才生效
        （实测改完 3 分钟仍读旧值，同时 getRemoteData 已经是新值）。这里优先用
        明文的 getRemoteData，拿不到再退回 getRemoteVar。
        """
        if self._sdk is None:
            return None
        for getter in ("getRemoteData", "getRemoteVar"):
            try:
                r = getattr(self._sdk, getter)(key)
            except Exception:  # noqa: BLE001 - 远程层出问题不能把异常抛进界面
                continue
            if not getattr(r, "success", False):
                continue
            value = getattr(r, "value", None)
            if value is None:
                continue
            return str(value or "")
        return None

    # ---------------------------------------------------- 启动闸门（版本/开关）
    def fetch_program_detail(self) -> dict:
        """程序详情：强制更新标记与最新版本号。拿不到返回空字典，调用方放行。"""
        if self._sdk is None:
            return {}
        try:
            r = self._sdk.getProgramDetail()
        except Exception:  # noqa: BLE001 - 详情失败不能挡住登录
            return {}
        if not getattr(r, "success", False):
            return {}
        current = getattr(r, "currentVersion", None)
        download_url = ""
        version_desc = ""
        if isinstance(current, dict):
            download_url = str(
                current.get("versionDownUrl") or current.get("version_down_url") or ""
            ).strip()
            # 版本说明在 currentVersion.versionDesc（不是 notice）：notice 是公告，
            # 拿来当「更新内容」会把公告显示在更新弹窗里。
            version_desc = str(
                current.get("versionDesc") or current.get("versionDescription") or ""
            ).strip()
        return {
            "force_update": _as_bool(getattr(r, "forceUpdateDict", None)),
            "latest_version": _latest_version(current),
            "download_url": download_url,
            "version_desc": version_desc,
            "notice": str(getattr(r, "notice", "") or ""),
        }

    def startup_policy(self) -> dict:
        """启动闸门数据：强制更新 + 最低版本 + 紧急开关 + 下载地址。"""
        detail = self.fetch_program_detail()
        return {
            "force_update": detail.get("force_update", False),
            "latest_version": detail.get("latest_version", ""),
            "download_url": detail.get("download_url", ""),
            "min_version": str(self.remote_var(MIN_VERSION_VAR) or "").strip(),
            "kill_switch": str(self.remote_var(KILL_SWITCH_VAR) or "").strip(),
        }

    # ------------------------------------------------- 票据（服务端签发/校验）
    def remote_ticket_sign(self, device_id: str, expires_at: float) -> str:
        """让远程函数 dyops_ticket_v1 签发票据；不可用返回空串（调用方回退本地）。"""
        if self._sdk is None:
            return ""
        try:
            response = self._sdk.callFunction(
                TICKET_FUNCTION,
                {"action": "issue", "device": str(device_id),
                 "exp": "{:.0f}".format(float(expires_at))},
            )
        except Exception:  # noqa: BLE001 - 远程签不了就走本地
            return ""
        if not getattr(response, "success", False):
            return ""
        try:
            payload = json.loads(getattr(response, "result", "") or "{}")
        except (TypeError, ValueError):
            return ""
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return ""
        signature = str(payload.get("sig") or "")
        return signature

    def remote_ticket_verify(self, device_id: str, expires_at: float, signature: str) -> int:
        """远程校验票据：1 通过 / 0 拒绝 / -1 不可用（回退本地）。"""
        if self._sdk is None:
            return -1
        try:
            response = self._sdk.callFunction(
                TICKET_FUNCTION,
                {"action": "verify", "device": str(device_id),
                 "exp": "{:.0f}".format(float(expires_at)), "sig": str(signature or "")},
            )
        except Exception:  # noqa: BLE001
            return -1
        if not getattr(response, "success", False):
            return -1
        try:
            payload = json.loads(getattr(response, "result", "") or "{}")
        except (TypeError, ValueError):
            return -1
        if not isinstance(payload, dict) or "ok" not in payload:
            return -1
        return 1 if payload.get("ok") else 0

    # ---------------------------------------------------- 关键选择器（远程下发）
    def fetch_remote_selectors(self) -> dict:
        """从 dyops_selectors_v1 取关键选择器；失败返回空字典（功能静默失灵）。"""
        if self._sdk is None:
            return {}
        try:
            response = self._sdk.callFunction(SELECTOR_FUNCTION, [])
        except Exception:  # noqa: BLE001 - 拿不到就不装，交给调用方降级
            return {}
        if not getattr(response, "success", False):
            return {}
        raw = getattr(response, "result", None)
        if not isinstance(raw, str) or not raw:
            return {}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return {}
        rows = payload.get("selectors")
        if not isinstance(rows, dict):
            return {}
        return {str(k): v for k, v in rows.items() if isinstance(v, str) and v.strip()}

    def fetch_video_ticket(self) -> dict:
        """Fetch and validate the short-lived keyword-video authorization ticket."""
        return self._fetch_ticket(VIDEO_TICKET_FUNCTION, "keyword_video", "视频采集")

    def fetch_comment_ticket(self) -> dict:
        """Fetch and validate the short-lived comment-collection ticket."""
        return self._fetch_ticket(COMMENT_TICKET_FUNCTION, "comment_collect", "评论采集")

    def fetch_message_ticket(self) -> dict:
        """Fetch and validate the daily private-message authorization ticket."""
        return self._fetch_ticket(MESSAGE_TICKET_FUNCTION, "message_send", "消息发送")

    def fetch_nurture_ticket(self) -> dict:
        """Fetch and validate the daily automatic-nurture authorization ticket."""
        return self._fetch_ticket(NURTURE_TICKET_FUNCTION, "auto_nurture", "自动养号")

    def _log_ticket(self, feature: str, label: str, started: float, result: dict,
                    trace_id: str = "", resp_time: str = "") -> dict:
        """授权票据的观测日志：谁、哪台设备、哪个版本、取票结果。"""
        _LOG.info(
            "[授权] feature=%s label=%s ok=%s lease=%s msg=%s device=%s ver=%s trace=%s resp=%s cost=%.0fms",
            feature,
            label,
            bool(result.get("success")),
            result.get("lease_seconds", ""),
            result.get("message") or "",
            self.device_id()[:8],
            self._config.app_version,
            trace_id or "-",
            resp_time or "-",
            (time.monotonic() - started) * 1000,
        )
        return result

    def _fetch_ticket(self, function_name: str, feature: str, label: str) -> dict:
        started = time.monotonic()
        trace_id = ""
        resp_time = ""

        def done(result: dict) -> dict:
            self._log_ticket(feature, label, started, result, trace_id, resp_time)
            return result

        if self._sdk is None:
            return done({"success": False, "transient": False, "message": "Kauth 未登录"})
        try:
            response = self._sdk.callFunction(function_name, [])
        except Exception as exc:  # noqa: BLE001 - network errors are handled by the lease
            return done({"success": False, "transient": True, "message": "远程授权连接失败：{}".format(exc)})

        trace_id = str(getattr(response, "traceId", "") or "")
        resp_time = str(getattr(response, "respTime", "") or "")

        if not getattr(response, "success", False):
            message = str(getattr(response, "msg", "") or "远程授权失败")
            code = getattr(response, "code", None)
            try:
                code = int(code)
            except (TypeError, ValueError):
                code = None
            transient = code == -1 or "通讯失败" in message or "网络" in message
            return done({"success": False, "transient": transient, "message": message})

        raw = getattr(response, "result", None)
        if not isinstance(raw, str) or not raw:
            return done({"success": False, "transient": False, "message": "远程授权返回内容为空"})
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return done({"success": False, "transient": False, "message": "远程授权返回格式无效"})
        if not isinstance(payload, dict):
            return done({"success": False, "transient": False, "message": "远程授权返回格式无效"})
        if payload.get("v") != 1 or payload.get("feature") != feature:
            return done({"success": False, "transient": False, "message": "远程授权版本或功能不匹配"})
        if payload.get("enabled") is not True:
            return done({"success": False, "transient": False, "message": "Kauth 已关闭{}授权".format(label)})
        try:
            lease_seconds = int(payload.get("lease_seconds"))
        except (TypeError, ValueError):
            lease_seconds = 0
        if not 30 <= lease_seconds <= 86400:
            return done({"success": False, "transient": False, "message": "远程授权有效期无效"})
        return done({"success": True, "lease_seconds": lease_seconds})

    # ------------------------------------------------------------------ login
    def _to_session(self, result: Any, fallback_msg: str = "") -> AuthSession:
        if result is None:
            return AuthSession(success=False, message=fallback_msg or "无响应")
        if getattr(result, "success", False):
            return AuthSession(
                success=True,
                user_id=getattr(result, "userId", "") or "",
                nick_name=getattr(result, "nickName", "") or "",
                message=getattr(result, "msg", "") or "成功",
            )
        return AuthSession(
            success=False,
            message=getattr(result, "msg", "") or fallback_msg or "验证失败",
        )

    def login_by_account(self, username: str, password: str) -> AuthSession:
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            u = username.strip().upper()
            r = self._sdk.pwdLogin(u, password, "", "")
            s = self._to_session(r, "账号或密码错误")
            if s.success:
                self.current_username = u
            return s
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def login_by_card(self, card_key: str) -> AuthSession:
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.kaPwdLogin(
                card_key, self._config.kauth_platform_type, "", ""
            )
            s = self._to_session(r, "卡密无效或已过期")
            if s.success:
                self.current_user_id = str(getattr(r, "userId", "") or "")
            return s
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def trial_login(self) -> AuthSession:
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.trialLogin()
            s = self._to_session(r, "试用失败或已用完")
            if s.success:
                self.current_user_id = str(getattr(r, "userId", "") or "")
            return s
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def register(
        self, username: str, password: str, nickname: str, card_key: str = ""
    ) -> AuthSession:
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            u = username.strip().upper()
            r = self._sdk.register(
                u, password, nickname or u, card_key, "", ""
            )
            return self._to_session(r, "注册失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def fetch_user_info(self) -> AuthSession:
        """登录后拉取用户信息（到期时间/剩余次数）。"""
        if self._sdk is None:
            return AuthSession(success=False, message="未初始化")
        try:
            r = self._sdk.userInfo()
            if getattr(r, "success", False):
                return AuthSession(
                    success=True,
                    expire_time=getattr(r, "serverExpireTime", "") or "",
                    remain_count=getattr(r, "serverRemainNum", None),
                    server_type=getattr(r, "serverType", "") or "",
                    message=getattr(r, "msg", "") or "",
                )
            return AuthSession(success=False, message=getattr(r, "msg", "") or "")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="查询用户信息失败：{}".format(exc))

    def logout(self) -> None:
        if self._sdk is not None:
            try:
                self._sdk.loginOut()
            except Exception:  # noqa: BLE001
                pass

    def fetch_program_notice(self) -> str:
        """获取程序公告（无需登录）。"""
        if not self.available():
            return ""
        try:
            r = self._sdk.getProgramDetail()
            if getattr(r, "success", False):
                return getattr(r, "notice", "") or ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    def fetch_expire_info(self) -> dict:
        """登录后获取到期时间/剩余次数。

        ``expired`` 只代表「服务端明确判定到期 / 会话失效」；链路问题单独放在
        ``network_error`` 里。两者混在一起时，一次 10 秒超时就会被界面当成到期，
        把人直接踢下线（网络一抖就弹「账号已过期」）。
        """
        if self._sdk is None:
            return {}
        try:
            r = self._sdk.userInfo()
        except Exception as exc:  # noqa: BLE001
            return {"network_error": "网络错误：{}".format(exc)}
        if getattr(r, "success", False):
            return {
                "expire_time": getattr(r, "serverExpireTime", "") or "",
                "remain_count": getattr(r, "serverRemainNum", None),
                "server_type": getattr(r, "serverType", "") or "",
                "expired": False,
            }
        msg = getattr(r, "msg", "") or ""
        code = getattr(r, "code", None)
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            code_int = None
        # code=-1 / 「与服务器通讯失败」/ 签名失败：本地或链路问题，不是到期判定。
        if code_int == -1 or "通讯失败" in msg or "签名" in msg:
            return {
                "network_error": "{}（code={}）".format(msg or "与服务器通讯失败", code)
            }
        return {"expired": True, "message": msg, "code": code}

    def recharge(self, login_name: str, card_key: str) -> AuthSession:
        """用卡密给账号续费。"""
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.recharge(login_name, card_key, "", "")
            return self._to_session(r, "续费失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def change_password(self, login_name: str, old_pwd: str, new_pwd: str) -> AuthSession:
        """修改密码。"""
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.changePassword(login_name, old_pwd, new_pwd, new_pwd, "", "")
            return self._to_session(r, "修改密码失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def unbind_device(self, login_name: str, password: str) -> AuthSession:
        """解绑账号绑定的设备（免登录）。"""
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.unbindDevice(login_name, password, "", "")
            return self._to_session(r, "解绑失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def unbind_by_card(self, card: str) -> AuthSession:
        """用卡密解绑设备。"""
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.unbindDeviceKaPwd(card)
            return self._to_session(r, "解绑失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def recharge_ka(self, card: str, target_card: str) -> AuthSession:
        """以卡充卡：用 card 给 target_card 续费。"""
        if not self.available():
            return AuthSession(success=False, message=self._last_error)
        try:
            r = self._sdk.rechargeKa(card, target_card)
            return self._to_session(r, "以卡充卡失败")
        except Exception as exc:  # noqa: BLE001
            return AuthSession(success=False, message="网络错误：{}".format(exc))

    def check_update(self) -> dict:
        """检查更新：取「程序详情版本」与「脚本版本」里较高的那个。

        只认脚本版本会出现「后台版本配置改成 1.0.3，客户端仍提示已是最新」；
        只认程序详情则会漏掉脚本管理里发布的版本。两个来源都看，取最高。
        """
        result = {"has_update": False, "version": "", "description": "", "download_url": ""}
        if not self.available():
            return result
        detail = self.fetch_program_detail()
        # 更新内容只认版本说明：脚本版本的 versionDescription → 版本配置的
        # versionDesc。拿公告（notice）充数会把公告文字显示成「更新内容」。
        candidates = [(str(detail.get("latest_version") or "").strip(), str(detail.get("version_desc") or ""))]
        try:
            r = self._sdk.getNewestScript("main")
            if getattr(r, "success", False) and getattr(r, "versionNumber", None):
                candidates.append((
                    str(r.versionNumber).strip(),
                    str(getattr(r, "versionDescription", "") or ""),
                ))
        except Exception:  # noqa: BLE001 - 脚本版本拿不到不影响详情来源
            pass
        newest, description = "", ""
        for version, desc in candidates:
            if not version:
                continue
            if not newest or _version_lt(newest, version):
                newest, description = version, desc
        if newest and _version_lt(self._config.app_version, newest):
            result["has_update"] = True
            result["version"] = newest
            result["description"] = description
            result["download_url"] = str(detail.get("download_url") or "")
        return result

    def get_update_download_url(self, version: str) -> str:
        """获取更新下载地址。"""
        try:
            dl = self._sdk.getScriptDownload("main", version)
            if dl.success and dl.downloadUrl:
                return dl.downloadUrl
        except Exception:
            pass
        return ""

    def start_heartbeat(self, on_fail, max_fail: int = 3):
        """启动心跳保活，每2分钟一次，连续失败max_fail次后回调on_fail。"""
        if not self.available():
            return
        try:
            self._sdk.autoPong(on_fail, max_fail)
        except Exception:
            pass

    def check_server_time(self) -> tuple[bool, str]:
        """校验本地时间与服务器时间差，超过 5 分钟视为异常。"""
        if not self.available():
            return False, self._last_error
        try:
            r = self._sdk.getServerTime()
            if not r.success or not getattr(r, "serverTimeSec", None):
                return False, "无法获取服务器时间"
            import time
            local_sec = int(time.time())
            diff = abs(local_sec - int(r.serverTimeSec))
            if diff > 300:
                return False, "本地时间与服务器时间相差 {} 秒，请校准系统时间".format(diff)
            return True, "时间校验通过"
        except Exception as exc:  # noqa: BLE001
            return False, "时间校验失败：{}".format(exc)
