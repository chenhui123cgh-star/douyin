import json
from dataclasses import dataclass, asdict
from typing import Optional, Any


@dataclass
class ApiResult:
    # 错误码
    code: int
    # 服务器返回的信息
    msg: str
    # 是否成功
    success: bool

    def toJson(self):
        return json.dumps(asdict(self), ensure_ascii=False)



@dataclass
class KaPwdLoginResp(ApiResult):
    # 用户ID
    userId: str = ""
    # 用户昵称
    nickName: str = ""
    # VMP 授权锁序列号：后台配置了 VMP 密钥且请求带了 hardwareId 时才下发，
    # 否则为空。客户端拿到后应回填给原生模块（VMProtectSetSerialNumber）。
    vmpSerial: str = ""


@dataclass
class ProgramDetailResp(ApiResult):
    programId: Optional[str] = None
    name: Optional[str] = None
    forceUpdateDict: Optional[dict] = None
    status: Optional[bool] = None
    enableRegisterDict: Optional[dict] = None
    notice: Optional[str] = None
    currentVersion: Optional[str] = None


@dataclass
class ServerTimeResp(ApiResult):
    serverTimeStr: Optional[str] = None
    serverTimeMill: Optional[int] = None
    serverTimeSec: Optional[int] = None


@dataclass
class KaConfigResp(ApiResult):
    config: Optional[str] = None


@dataclass
class UserConfigResp(ApiResult):
    config: Optional[str] = None


@dataclass
class CaptchaResp(ApiResult):
    captchaBase64: Optional[str] = None
    uuid: Optional[str] = None


@dataclass
class UserInfoResp(ApiResult):
    userId: Optional[str] = None
    serverExpireTime: Optional[str] = None
    serverRemainNum: Optional[int] = None
    serverType: Optional[str] = None
    trial: Optional[bool] = None


@dataclass
class RemoteFunctionResp(ApiResult):
    result: Optional[str] = None
    # 服务器链路追踪字段，写授权日志用；旧响应没有时为空。
    traceId: Optional[str] = None
    respTime: Optional[str] = None


@dataclass
class ScriptInfoResp(ApiResult):
    scriptName: Optional[str] = None
    versionNumber: Optional[str] = None
    versionDescription: Optional[str] = None
    scriptType: Optional[str] = None
    scriptReleaseTime: Optional[str] = None


@dataclass
class RemoteDataResp(ApiResult):
    value: Optional[str] = None


@dataclass
class RemoteVarResp(ApiResult):
    value: Optional[str] = None


@dataclass
class ScriptDownloadResp(ApiResult):
    downloadUrl: Optional[str] = None