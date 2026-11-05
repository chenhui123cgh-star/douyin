"""Kauth 网络验证客户端封装。

依赖官方 SDK 文件 ``kauth.py`` 与 ``httpResp.py``，放到本目录即可生效。
若 SDK 缺失，会给出明确提示而不是直接崩溃。
"""
from __future__ import annotations

import hashlib
import json
import platform
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig


VIDEO_TICKET_FUNCTION = "dyops_video_ticket_v1"
COMMENT_TICKET_FUNCTION = "dyops_comment_ticket_v1"
MESSAGE_TICKET_FUNCTION = "dyops_message_ticket_v1"
NURTURE_TICKET_FUNCTION = "dyops_nurture_ticket_v1"


def _generate_device_id() -> str:
    """基于硬件信息生成稳定的设备 ID。"""
    mac = ":".join(
        "{:02x}".format((uuid.getnode() >> elements) & 0xFF)
        for elements in range(0, 2 * 6, 2)
    )[::-1]
    raw = "".join([platform.node(), platform.system(), platform.processor(), mac])
    return hashlib.md5(raw.encode()).hexdigest()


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
            self._last_error = (
                "商户凭据缺失：先运行 tools/seal_kauth_secret.py 生成密钥模块，"
                "或设置环境变量 DYOPS_KAUTH_SECRET 后重启程序"
            )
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
            signType="RSA",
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
        """读远程变量。失败返回 None，成功返回字符串（可能是空串）。"""
        if self._sdk is None:
            return None
        try:
            r = self._sdk.getRemoteVar(key)
        except Exception:  # noqa: BLE001 - 远程层出问题不能把异常抛进界面
            return None
        if not getattr(r, "success", False):
            return None
        return str(getattr(r, "value", "") or "")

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

    def _fetch_ticket(self, function_name: str, feature: str, label: str) -> dict:
        if self._sdk is None:
            return {"success": False, "transient": False, "message": "Kauth 未登录"}
        try:
            response = self._sdk.callFunction(function_name, [])
        except Exception as exc:  # noqa: BLE001 - network errors are handled by the lease
            return {"success": False, "transient": True, "message": "远程授权连接失败：{}".format(exc)}

        if not getattr(response, "success", False):
            message = str(getattr(response, "msg", "") or "远程授权失败")
            code = getattr(response, "code", None)
            try:
                code = int(code)
            except (TypeError, ValueError):
                code = None
            transient = code == -1 or "通讯失败" in message or "网络" in message
            return {"success": False, "transient": transient, "message": message}

        raw = getattr(response, "result", None)
        if not isinstance(raw, str) or not raw:
            return {"success": False, "transient": False, "message": "远程授权返回内容为空"}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return {"success": False, "transient": False, "message": "远程授权返回格式无效"}
        if not isinstance(payload, dict):
            return {"success": False, "transient": False, "message": "远程授权返回格式无效"}
        if payload.get("v") != 1 or payload.get("feature") != feature:
            return {"success": False, "transient": False, "message": "远程授权版本或功能不匹配"}
        if payload.get("enabled") is not True:
            return {"success": False, "transient": False, "message": "Kauth 已关闭{}授权".format(label)}
        try:
            lease_seconds = int(payload.get("lease_seconds"))
        except (TypeError, ValueError):
            lease_seconds = 0
        if not 30 <= lease_seconds <= 86400:
            return {"success": False, "transient": False, "message": "远程授权有效期无效"}
        return {"success": True, "lease_seconds": lease_seconds}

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
        """检查脚本更新，服务器版本号大于本地则返回更新信息。"""
        result = {"has_update": False, "version": "", "description": "", "download_url": ""}
        if not self.available():
            return result
        try:
            r = self._sdk.getNewestScript("main")
            if r.success and r.versionNumber:
                def _ver_tuple(v):
                    parts = []
                    for x in str(v).split("."):
                        try: parts.append(int(x))
                        except ValueError: parts.append(0)
                    return tuple(parts)
                if _ver_tuple(r.versionNumber) > _ver_tuple(self._config.app_version):
                    result["has_update"] = True
                    result["version"] = r.versionNumber
                    result["description"] = r.versionDescription
        except Exception:  # noqa: BLE001
            pass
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
