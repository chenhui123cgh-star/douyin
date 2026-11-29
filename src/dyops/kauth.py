# 网络验证系统  Kauth.cn
__version__ = "1.0.2"
__author__ = "Kauth"

import base64
import hashlib
import json
import threading
import time
import uuid

import requests
import rsa
from Crypto.Cipher import AES
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA

from .httpResp import (
    ApiResult,
    KaPwdLoginResp,
    ProgramDetailResp,
    ServerTimeResp,
    KaConfigResp,
    UserConfigResp,
    CaptchaResp,
    UserInfoResp,
    RemoteFunctionResp,
    ScriptInfoResp,
    RemoteDataResp,
    RemoteVarResp,
    ScriptDownloadResp
)


class RSACryptoCompatible:
    """与Java RsaTools兼容的RSA加密类"""

    def __init__(self):
        """
        初始化RSA加密类
        :param public_key_str: 公钥字符串（可选）
        :param private_key_str: 私钥字符串（可选）
        """
        self._public_key = None
        self._private_key = None

    def encrypt_with_public_key(self, message, public_key_str=None):
        """
        使用公钥加密（与Java RsaTools兼容）
        :param message: 要加密的明文
        :param public_key_str: 公钥字符串（可选）
        :return: base64编码的密文字符串
        """
        public_key = self._get_public_key(public_key_str)
        # 使用PKCS1_v1_5而不是PKCS1_OAEP以兼容Java
        cipher = PKCS1_v1_5.new(public_key)

        if isinstance(message, str):
            message = message.encode('utf-8')

        # Java的RsaTools有分段处理，但我们这里简化处理
        # 对于较短的消息，直接加密
        encrypted_data = cipher.encrypt(message)
        return base64.b64encode(encrypted_data).decode('utf-8')

    def remove_pkcs1_padding(self, data: bytes) -> bytes:
        """
        去掉 PKCS#1 v1.5 padding
        """
        if not data.startswith(b"\x00\x01"):
            raise ValueError("Invalid PKCS#1 padding")
        idx = data.find(b"\x00", 2)
        if idx == -1:
            raise ValueError("Invalid PKCS#1 padding structure")
        return data[idx + 1:]

    def decrypt_with_public_key(self, encrypted_b64: str, public_key_str: str) -> str:
        # 1. 导入公钥（PKCS#8 PEM 格式）
        public_key = rsa.PublicKey.load_pkcs1_openssl_pem(public_key_str.encode('utf-8'))

        # 2. Base64 解码密文
        encrypted_bytes = base64.b64decode(encrypted_b64)

        # 3. 数学逆运算（私钥加密 → 公钥解密）
        decrypted_int = rsa.core.decrypt_int(
            rsa.transform.bytes2int(encrypted_bytes),
            public_key.e,
            public_key.n
        )
        decrypted_bytes = rsa.transform.int2bytes(decrypted_int)

        # 4. 补齐到公钥模长（1024 位 → 128 字节）
        key_length = (public_key.n.bit_length() + 7) // 8
        decrypted_bytes = decrypted_bytes.rjust(key_length, b'\x00')

        # 5. 去掉 PKCS#1 padding
        decrypted_bytes = self.remove_pkcs1_padding(decrypted_bytes)

        # 6. 转成 UTF-8 字符串返回
        return decrypted_bytes.decode('utf-8')

    def _get_public_key(self, public_key_str=None):
        """获取公钥对象"""
        if public_key_str:
            return RSA.import_key(public_key_str)
        elif self._public_key:
            return self._public_key
        else:
            raise ValueError("未提供公钥")

    def _get_private_key(self, private_key_str=None):
        """获取私钥对象"""
        if private_key_str:
            return RSA.import_key(private_key_str)
        elif self._private_key:
            return self._private_key
        else:
            raise ValueError("未提供私钥")

    def set_public_key(self, public_key_str):
        """设置公钥"""
        self._public_key = RSA.import_key(public_key_str)

    def set_private_key(self, private_key_str):
        """设置私钥"""
        self._private_key = RSA.import_key(private_key_str)


class KauthConfig:
    def __init__(self, apiDomain="", merchantPublicKey="", programId="", programSecret="", signType="", deviceId=""):
        self.apiDomain = apiDomain
        self.merchantPublicKey = "-----BEGIN PUBLIC KEY-----\n" + merchantPublicKey + "\n-----END PUBLIC KEY-----"
        self.programId = programId
        self.programSecret = programSecret
        self.signType = signType
        self.deviceId = deviceId

    def __str__(self):
        return f"KauthConfig(domain={self.apiDomain}, programId={self.programId})"


class Kauth:

    def __init__(self, apiDomain, merchantPublicKey, programId, programSecret, signType, deviceId):
        # 直接通过构造函数初始化配置
        self.kauthConfig = KauthConfig(
            apiDomain=apiDomain,
            merchantPublicKey=merchantPublicKey,
            programId=programId,
            programSecret=programSecret,
            signType="RSA_V2",
            deviceId=deviceId
        )
        self.token = ""
        self._auto_pong_thread = None
        self._auto_pong_lock = threading.Lock()
        # 最近一次「验签通过」的响应：url/body/nonce/time/code/reqNonce/sign。
        # 这七项足以让白名单公钥在离线状态下重算一次签名校验，因此可以当作
        # 服务端签发的、不可伪造的授权凭证使用（见 server_voucher.py）。
        self.last_assertion = None

    def __generate_uuid(self):
        return str(uuid.uuid4()).replace('-', '')

    def __aes_encrypt(self, data_dict, key_str):
        if len(key_str) >= 16:
            key_bytes = key_str[:16].encode('utf-8')
        else:
            key_bytes = key_str.encode('utf-8') + b'0' * (16 - len(key_str))
        data_bytes = data_dict.encode('utf-8')
        block_size = 16
        # 总是进行填充，即使长度已经是16的倍数
        padding_length = block_size - (len(data_bytes) % block_size)
        padded_data = data_bytes + b'\x00' * padding_length
        cipher = AES.new(key_bytes, AES.MODE_ECB)
        encrypted = cipher.encrypt(padded_data)
        return base64.b64encode(encrypted).decode('utf-8')

    def __aes_decrypt(self, encrypted_data, key_str):
        # 1. 处理密钥 - 与Java版本保持一致
        if len(key_str) >= 16:
            key_bytes = key_str[:16].encode('utf-8')
        else:
            key_bytes = key_str.encode('utf-8') + b'0' * (16 - len(key_str))
        # 2. 解密
        encrypted_bytes = base64.b64decode(encrypted_data)
        cipher = AES.new(key_bytes, AES.MODE_ECB)
        decrypted_bytes = cipher.decrypt(encrypted_bytes)
        # 3. 去除ZeroPadding并转换为字符串
        decrypted_str = decrypted_bytes.decode('utf-8').rstrip('\x00')
        return decrypted_str

    def __verify_server_signature(self, url, response_body, response_headers, ka_nonce, resp_code):
        try:
            # 从响应头中提取签名相关字段
            response_nonce = response_headers.get('ka-nonce') or response_headers.get('KA-NONCE')
            response_time = response_headers.get('ka-time') or response_headers.get('KA-TIME')
            response_sign = response_headers.get('ka-sign') or response_headers.get('KA-SIGN')
            # 检查必要的响应头是否存在
            if not response_sign or not response_nonce or not response_time:
                return False
            # 构建签名模板。code 必须用服务器实际业务码，失败响应不是 200
            response_sign_template = "url:" + url + "\n" + "body:" + response_body + "\n" + "nonce:" + response_nonce + "\n" + "time:" + response_time + "\ncode:" + str(resp_code) + "\nrequestNonce:" + ka_nonce
            # 使用与Java兼容的方式计算MD5哈希
            local_md5 = hashlib.md5(response_sign_template.encode('utf-8')).hexdigest()
            # 使用RSA公钥解密签名
            try:
                rsa = RSACryptoCompatible()
                decrypted_signature = rsa.decrypt_with_public_key(response_sign, self.kauthConfig.merchantPublicKey)
                # 比较解密后的签名与本地计算的MD5
                if local_md5 == decrypted_signature:
                    return True
                else:
                    # 尝试去除空白字符后再比较
                    trimmed_local = local_md5.strip()
                    trimmed_server = decrypted_signature.strip()
                    if trimmed_local == trimmed_server:
                        return True
                    # 尝试转换为小写后再比较
                    if trimmed_local.lower() == trimmed_server.lower():
                        return True
                return False
            except (ValueError, Exception) as e:
                print(f"签名解密失败: {e}")
                return False
        except Exception as e:
            print(f"签名处理异常: {e}")
            return False

    def __httpPost(self, url, data):
        ka_time = int(time.time() * 1000)
        ka_nonce = self.__generate_uuid()
        requestUrl = self.kauthConfig.apiDomain + url
        dataJson = ""
        dataJsonAes = ""
        if data:
            dataJson = json.dumps(data)
            dataJsonAes = self.__aes_encrypt(dataJson, self.kauthConfig.programSecret)
        signTemplate = "url:" + url + "\n" + "body:" + dataJson + "\n" + "nonce:" + ka_nonce + "\n" + "time:" + str(
            ka_time)
        md5_hash = hashlib.md5(signTemplate.encode('utf-8')).hexdigest()
        rsa = RSACryptoCompatible()
        requestSign = rsa.encrypt_with_public_key(md5_hash, self.kauthConfig.merchantPublicKey)
        # 实现HTTP POST请求
        headers = {
            "Program-Id": self.kauthConfig.programId,
            "ka-nonce": ka_nonce,
            "ka-time": str(ka_time),
            "ka-sign-type": self.kauthConfig.signType,
            "ka-sign": requestSign,
            "accesstoken": self.token,
            "Content-Type": "application/json"
        }
        try:
            # 必须加超时：requests 默认无超时会无限阻塞。启动阶段 fetch_program_notice
            # 走到这里，一旦卡密服务器网络不通，激活窗口会一直弹不出来、程序卡死在
            # 启动早期（进程内存停在 10MB 上下），用户看到的就是「程序没启动」。
            response = requests.post(requestUrl, data=dataJsonAes, headers=headers, timeout=10)
            if response.status_code == 200:
                responseJson = response.json()
                # 解密响应数据
                responseDataJsonStr = ""
                if responseJson.get("data"):
                    try:
                        responseDataJsonStr = self.__aes_decrypt(responseJson["data"], self.kauthConfig.programSecret)
                        # print("解密后的响应数据: ", responseDataJsonStr)
                    except Exception as decrypt_error:
                        print(f"响应数据解密失败: {decrypt_error}")
                        return {
                            "code": "-1",
                            "msg": "响应数据解密失败",
                            "success": False,
                            "data": None
                        }

                # 过滤器拒绝时没有签名头，直接返回服务器原文
                has_sign_header = response.headers.get("ka-sign") or response.headers.get("ka-nonce")
                if not has_sign_header:
                    return {
                        "code": str(responseJson.get("code", "1")),
                        "msg": responseJson.get("msg") or "与服务器通讯失败",
                        "success": responseJson.get("code") == 200,
                        "data": None
                    }
                # 验证服务器签名
                is_signature_valid = self.__verify_server_signature(url, responseDataJsonStr, response.headers,
                                                                    ka_nonce, responseJson.get("code"))
                if not is_signature_valid:
                    return {
                        "code": "1",
                        "msg": "(签名错误)与服务器通讯失败，请尝试稍后重试！",
                        "success": False,
                        "data": None
                    }
                # 验签通过的原始材料。客户端只有公钥，没有商户私钥，
                # 因此这一段伪造不出来，可以长期保存当授权凭证用。
                assertion = {
                    "url": url,
                    "body": responseDataJsonStr,
                    "nonce": response.headers.get("ka-nonce") or response.headers.get("KA-NONCE") or "",
                    "time": response.headers.get("ka-time") or response.headers.get("KA-TIME") or "",
                    "code": str(responseJson.get("code", "")),
                    "reqNonce": ka_nonce,
                    "sign": response.headers.get("ka-sign") or response.headers.get("KA-SIGN") or "",
                }
                self.last_assertion = assertion
                # 构建返回结果
                resultData = {
                    "code": str(responseJson["code"]),
                    "msg": responseJson["msg"],
                    "success": responseJson["code"] == 200,
                    "data": None,
                    # 追踪字段：授权日志里定位一次调用时用，旧版响应没有则为空。
                    "traceId": responseJson.get("traceId", ""),
                    "respTime": responseJson.get("respTime", ""),
                    "_assertion": assertion,
                }
                if responseDataJsonStr:
                    try:
                        resultData["data"] = json.loads(responseDataJsonStr)
                    except Exception as parse_error:
                        print(f"响应数据JSON解析失败: {parse_error}")
                        resultData["data"] = responseDataJsonStr

                return resultData
            else:
                return {
                    "code": "-1",
                    "msg": "与服务器通讯失败:" + str(response.status_code),
                    "success": False,
                    "data": None
                }
        except Exception as e:
            print("HTTP请求失败:", e)
            return None

    def __get_device_id(self):
        """
        获取设备ID
        :return: 设备ID字符串
        """
        # 在Python环境中，我们可以使用uuid作为设备ID
        return self.kauthConfig.deviceId

    # 查询程序详情
    def getProgramDetail(self):
        """
        查询程序详情
        :return: ProgramDetailResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/program/detail", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ProgramDetailResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ProgramDetailResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        if httpResult["success"]:
            result.programId = httpResult["data"].get("programId")
            result.name = httpResult["data"].get("name")
            result.forceUpdateDict = httpResult["data"].get("forceUpdateDict")
            result.status = httpResult["data"].get("status") == "enable"
            result.enableRegisterDict = httpResult["data"].get("enableRegisterDict")
            result.notice = httpResult["data"].get("notice")
            result.currentVersion = httpResult["data"].get("currentVersion")

        return result

    # 查询服务器时间
    def getServerTime(self):
        """
        查询服务器时间
        :return: ServerTimeResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/program/serverTime", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ServerTimeResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ServerTimeResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        if httpResult["success"]:
            result.serverTimeStr = httpResult["data"].get("serverTimeStr")
            result.serverTimeMill = httpResult["data"].get("serverTimeMill")
            result.serverTimeSec = httpResult["data"].get("serverTimeSec")

        return result

    # 获取卡密配置
    def getKaConfig(self):
        """
        获取卡密配置
        :return: KaConfigResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/custom/config/getKaConfig", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return KaConfigResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                config=""
            )

        result = KaConfigResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            config=""
        )

        if httpResult["success"]:
            result.config = httpResult["data"].get("config", "")

        return result

    # 修改卡密配置
    def updateKaConfig(self, config):
        """
        修改卡密配置
        :param config: 配置内容
        :return: ApiResult 对象
        """
        param = {
            "config": config
        }
        httpResult = self.__httpPost("/api/consumer/custom/config/updateKaConfig", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 卡密登录
    def kaPwdLogin(self, kaPwd, platformType, captchaCode, captchaUuid, hardwareId=""):
        param = {
            "kaPwd": kaPwd,
            "platformType": platformType,
            "deviceId": self.kauthConfig.deviceId,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid,
        }
        if hardwareId:
            param["hardwareId"] = hardwareId
        httpResult = self.__httpPost("/api/consumer/user/kaLogin", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return KaPwdLoginResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                userId="",
                nickName=""
            )

        # 正确的方式
        result = KaPwdLoginResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            userId="",  # 先给默认值
            nickName=""  # 先给默认值
        )
        if httpResult["success"] == True:
            self.token = httpResult["data"]["token"]
            result.userId = httpResult["data"]["userId"]  # 注意字段顺序
            result.nickName = httpResult["data"]["nickName"]  # 注意字段顺序
            result.vmpSerial = httpResult["data"].get("vmpSerial", "") or ""
        return result

    # 获取用户配置
    def getUserConfig(self):
        """
        获取用户配置
        :return: UserConfigResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/custom/config/getUserConfig", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return UserConfigResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                config=""
            )

        result = UserConfigResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            config=""
        )

        if httpResult["success"] and httpResult["data"] is not None and httpResult["data"].get("config") is not None:
            result.config = httpResult["data"]["config"]

        return result

    # 修改用户配置
    def updateUserConfig(self, config):
        """
        修改用户配置
        :param config: 配置内容
        :return: ApiResult 对象
        """
        param = {
            "config": config
        }
        httpResult = self.__httpPost("/api/consumer/custom/config/updateUserConfig", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 解绑当前登录设备
    def unBindLoginDevice(self):
        """
        解绑当前登录设备
        :return: ApiResult 对象
        """
        httpResult = self.__httpPost("/api/consumer/device/unBindDevice", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 获取图形验证码
    def getCaptcha(self, uuid):
        """
        获取图形验证码
        :param uuid: UUID
        :return: CaptchaResp 对象
        """
        param = {
            "uuid": uuid
        }
        httpResult = self.__httpPost("/api/consumer/user/captcha", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return CaptchaResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                captchaBase64="",
                uuid=""
            )

        result = CaptchaResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            captchaBase64="",
            uuid=""
        )

        if httpResult["success"] and httpResult["data"] is not None:
            result.captchaBase64 = httpResult["data"].get("captchaBase64", "")
            result.uuid = httpResult["data"].get("uuid", "")

        return result

    # 用户修改密码
    def changePassword(self, loginName, oldPassword, newPassword, confirmPassword, captchaCode, captchaUuid):
        """
        用户修改密码
        :param loginName: 登录名
        :param oldPassword: 旧密码
        :param newPassword: 新密码
        :param confirmPassword: 确认密码
        :param captchaCode: 验证码
        :param captchaUuid: 验证码UUID
        :return: ApiResult 对象
        """
        param = {
            "loginName": loginName,
            "oldPassword": oldPassword,
            "newPassword": newPassword,
            "confirmPassword": confirmPassword,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid
        }
        httpResult = self.__httpPost("/api/consumer/user/changePassword", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 退出登录
    def loginOut(self):
        """
        退出登录
        :return: ApiResult 对象
        """
        httpResult = self.__httpPost("/api/consumer/user/loginOut", None)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 账号密码登录
    def pwdLogin(self, loginName, password, captchaCode, captchaUuid, hardwareId=""):
        """
        账号密码登录
        :param loginName: 登录名
        :param password: 密码
        :param captchaCode: 验证码
        :param captchaUuid: 验证码UUID
        :param hardwareId: VMP 硬件ID（可选，未启用授权锁时留空）
        :return: KaPwdLoginResp 对象
        """
        deviceId = self.__get_device_id()

        param = {
            "loginName": loginName,
            "password": password,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid,
            "deviceId": deviceId
        }
        if hardwareId:
            param["hardwareId"] = hardwareId
        httpResult = self.__httpPost("/api/consumer/user/pwdlogin", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return KaPwdLoginResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                userId="",
                nickName=""
            )

        result = KaPwdLoginResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            userId="",
            nickName=""
        )

        if httpResult["success"] and httpResult["data"] is not None:
            result.userId = httpResult["data"].get("userId", "")
            result.nickName = httpResult["data"].get("nickName", "")
            self.token = httpResult["data"].get("token", "")
            result.vmpSerial = httpResult["data"].get("vmpSerial", "") or ""

        return result

    # 账号充值
    def recharge(self, loginName, kaPassword, captchaCode, captchaUuid):
        """
        账号充值
        :param loginName: 登录名
        :param kaPassword: 卡密密码
        :param captchaCode: 验证码
        :param captchaUuid: 验证码UUID
        :return: ApiResult 对象
        """
        deviceId = self.__get_device_id()

        param = {
            "loginName": loginName,
            "kaPassword": kaPassword,
            "deviceId": deviceId,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid
        }
        httpResult = self.__httpPost("/api/consumer/user/recharge", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 以卡充卡
    def rechargeKa(self, cardPwd, rechargeCardPwd):
        """
        以卡充卡
        :param cardPwd: 卡密密码
        :param rechargeCardPwd: 充值卡密密码
        :return: ApiResult 对象
        """
        param = {
            "cardPwd": cardPwd,
            "rechargeCardPwd": rechargeCardPwd
        }
        httpResult = self.__httpPost("/api/consumer/user/rechargeKa", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 用户注册
    def register(self, loginName, password, nickName, kaPassword, captchaCode, captchaUuid):
        """
        用户注册
        :param loginName: 登录名
        :param password: 密码
        :param nickName: 昵称
        :param kaPassword: 卡密密码
        :param captchaCode: 验证码
        :param captchaUuid: 验证码UUID
        :return: ApiResult 对象
        """
        deviceId = self.__get_device_id()

        param = {
            "loginName": loginName,
            "password": password,
            "kaPassword": kaPassword,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid,
            "nickName": nickName,
            "deviceId": deviceId
        }
        httpResult = self.__httpPost("/api/consumer/user/register", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        if httpResult["success"] and httpResult["data"] is not None:
            # 这里可以添加额外的字段处理，如果需要的话
            pass

        return result

    # 试用登录
    def trialLogin(self, hardwareId=""):
        """
        试用登录
        :param hardwareId: VMP 硬件ID（可选）
        :return: KaPwdLoginResp 对象
        """
        deviceId = self.__get_device_id()

        param = {
            "deviceId": deviceId
        }
        if hardwareId:
            param["hardwareId"] = hardwareId
        httpResult = self.__httpPost("/api/consumer/user/trialLogin", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return KaPwdLoginResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                userId="",
                nickName=""
            )

        result = KaPwdLoginResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            userId="",
            nickName=""
        )

        if httpResult["success"] and httpResult["data"] is not None:
            result.userId = httpResult["data"].get("userId", "")
            result.nickName = httpResult["data"].get("nickName", "")
            self.token = httpResult["data"].get("token", "")
            result.vmpSerial = httpResult["data"].get("vmpSerial", "") or ""

        return result

    # 解绑设备-账号（免登录）
    def unbindDevice(self, loginName, password, captchaCode, captchaUuid):
        """
        解绑设备（免登录）
        :param loginName: 登录名
        :param password: 密码
        :param captchaCode: 验证码
        :param captchaUuid: 验证码UUID
        :return: ApiResult 对象
        """
        deviceId = self.__get_device_id()

        param = {
            "loginName": loginName,
            "password": password,
            "captchaCode": captchaCode,
            "captchaUuid": captchaUuid,
            "deviceId": deviceId
        }
        httpResult = self.__httpPost("/api/consumer/user/unbindDevice", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 解绑设备-卡密（免登录）  注意只能在被绑定的设备上解绑
    def unbindDeviceKaPwd(self, kaPwd):
        deviceId = self.__get_device_id()
        param = {
            "kaPwd": kaPwd,
            "deviceId": deviceId
        }
        httpResult = self.__httpPost("/api/consumer/user/unbindDeviceKaPwd", param)
        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )
        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )
        return result

    # 获取用户信息
    def userInfo(self):
        """
        获取用户信息
        :return: UserInfoResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/user/userInfo", None)
        # 处理httpResult可能为None的情况
        if httpResult is None:
            return UserInfoResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                userId=None,
                serverExpireTime="",
                serverRemainNum=None,
                serverType="",
                trial=False
            )
        result = UserInfoResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            userId=None,
            serverExpireTime="",
            serverRemainNum=None,
            serverType="",
            trial=False
        )
        if httpResult["success"] and httpResult["data"] is not None:
            result.userId = httpResult["data"].get("userId")
            result.serverExpireTime = httpResult["data"].get("serverExpireTime", "")
            result.serverRemainNum = httpResult["data"].get("serverRemainNum")
            result.serverType = httpResult["data"].get("serverType", "")
            result.trial = httpResult["data"].get("trial", False)
        return result

    ## 手动调用心跳接口
    def pong(self):
        """
        获取用户信息
        :return: UserInfoResp 对象
        """
        httpResult = self.__httpPost("/api/consumer/user/pong", None)
        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
            )
        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
        )
        return result

    def __safe_invoke_auto_pong_callback(self, callback, reason):
        try:
            callback(reason)
        except Exception as callback_error:
            print("autoPong callback 执行失败:", callback_error)

    def autoPong(self, onFailCallback, maxFailCount):
        """
        自动维持心跳（子线程每 2 分钟执行一次）
        :param onFailCallback: 心跳失败回调，参数为失败原因字符串
        :param maxFailCount: 最大允许失败次数（仅对 code < 200 的失败生效）
        """
        if not callable(onFailCallback):
            raise ValueError("onFailCallback 必须是可调用对象")

        if not isinstance(maxFailCount, int) or maxFailCount <= 0:
            raise ValueError("maxFailCount 必须是大于 0 的整数")

        with self._auto_pong_lock:
            # 只允许启动一次，避免重复开启多个心跳线程
            if self._auto_pong_thread is not None and self._auto_pong_thread.is_alive():
                return

            def _auto_pong_worker():
                transient_fail_count = 0

                while True:
                    try:
                        pong_result = self.pong()
                        pong_json = pong_result.toJson()
                        pong_dict = json.loads(pong_json)
                        code = int(pong_dict.get("code", -1))
                        msg = pong_dict.get("msg", "")
                        if code == 200:
                            transient_fail_count = 0
                        elif code < 200:
                            transient_fail_count += 1
                            if transient_fail_count >= maxFailCount:
                                self.__safe_invoke_auto_pong_callback(
                                    onFailCallback,
                                    "心跳失败（网络抖动/临时异常）且连续失败次数达到上限，code=" + str(
                                        code) + "，msg=" + str(msg)
                                )
                                break
                        else:
                            reason = "心跳失败（系统禁用或业务异常），code=" + str(code) + "，msg=" + str(msg)
                            self.__safe_invoke_auto_pong_callback(onFailCallback, reason)
                            break
                    except Exception as e:
                        transient_fail_count += 1
                        if transient_fail_count >= maxFailCount:
                            self.__safe_invoke_auto_pong_callback(
                                onFailCallback,
                                "心跳执行异常且连续失败次数达到上限：" + str(e)
                            )
                            break

                    # 每 2 分钟执行一次
                    time.sleep(120)

            self._auto_pong_thread = threading.Thread(target=_auto_pong_worker, daemon=True)
            self._auto_pong_thread.start()

    # 添加远程数据
    def addRemoteData(self, key, value):
        """
        添加远程数据
        :param key: 键
        :param value: 值
        :return: ApiResult 对象
        """
        param = {
            "key": key,
            "value": value
        }
        httpResult = self.__httpPost("/api/consumer/remote/addRemoteData", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 调用远程函数
    def callFunction(self, functionName, functionParams):
        """
        调用远程函数
        :param functionName: 函数名
        :param functionParams: 函数参数
        :return: RemoteFunctionResp 对象
        """
        param = {
            "functionName": functionName,
            "functionParams": functionParams
        }
        httpResult = self.__httpPost("/api/consumer/remote/callFunction", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return RemoteFunctionResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                result=""
            )

        result = RemoteFunctionResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            result="",
            traceId=httpResult.get("traceId", ""),
            respTime=httpResult.get("respTime", ""),
        )

        if httpResult["success"] and httpResult["data"] is not None and httpResult["data"].get("result") is not None:
            result.result = httpResult["data"]["result"]

        return result

    # 删除远程数据
    def deleteRemoteData(self, key):
        """
        删除远程数据
        :param key: 键
        :return: ApiResult 对象
        """
        param = {
            "key": key
        }
        httpResult = self.__httpPost("/api/consumer/remote/deleteRemoteData", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )

        return result

    # 查询最新的脚本信息
    def getNewestScript(self, scriptName):
        """
        查询最新的脚本信息
        :param scriptName: 脚本名称
        :return: ScriptInfoResp 对象
        """
        param = {
            "scriptName": scriptName
        }
        httpResult = self.__httpPost("/api/consumer/remote/getNewestScript", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ScriptInfoResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                scriptName="",
                versionNumber="",
                versionDescription="",
                scriptType="",
                scriptReleaseTime=""
            )

        result = ScriptInfoResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            scriptName="",
            versionNumber="",
            versionDescription="",
            scriptType="",
            scriptReleaseTime=""
        )

        if httpResult["success"] and httpResult["data"] is not None:
            result.scriptName = httpResult["data"].get("scriptName", "")
            result.versionNumber = httpResult["data"].get("versionNumber", "")
            result.versionDescription = httpResult["data"].get("versionDescription", "")
            result.scriptType = httpResult["data"].get("scriptType", "")
            result.scriptReleaseTime = httpResult["data"].get("scriptReleaseTime", "")

        return result

    # 获取远程数据
    def getRemoteData(self, key):
        """
        获取远程数据
        :param key: 键
        :return: RemoteDataResp 对象
        """
        param = {
            "key": key
        }
        httpResult = self.__httpPost("/api/consumer/remote/getRemoteData", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return RemoteDataResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                value=""
            )

        result = RemoteDataResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            value=""
        )

        if httpResult["success"] and httpResult["data"] is not None and httpResult["data"].get("value") is not None:
            result.value = httpResult["data"]["value"]

        return result

    # 获取远程变量
    def getRemoteVar(self, key):
        """
        获取远程变量
        :param key: 键
        :return: RemoteVarResp 对象
        """
        param = {
            "key": key
        }
        httpResult = self.__httpPost("/api/consumer/remote/getRemoteVar", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return RemoteVarResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                value=""
            )

        result = RemoteVarResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            value=""
        )

        if httpResult["success"] and httpResult["data"] is not None and httpResult["data"].get("value") is not None:
            result.value = httpResult["data"]["value"]

        return result

    # 获取脚本临时下载地址
    def getScriptDownload(self, scriptName, versionNumber):
        """
        获取脚本临时下载地址
        :param scriptName: 脚本名称
        :param versionNumber: 版本号
        :return: ScriptDownloadResp 对象
        """
        param = {
            "scriptName": scriptName,
            "versionNumber": versionNumber
        }
        httpResult = self.__httpPost("/api/consumer/remote/getScriptDownload", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ScriptDownloadResp(
                code=-1,
                msg="与服务器通讯失败",
                success=False,
                downloadUrl=""
            )

        result = ScriptDownloadResp(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"],
            downloadUrl=""
        )

        if httpResult["success"] and httpResult["data"] is not None and httpResult["data"].get(
                "downloadUrl") is not None:
            result.downloadUrl = self.kauthConfig.apiDomain + httpResult["data"]["downloadUrl"]

        return result

    # 更新远程数据
    def updateRemoteData(self, key, value):
        """
        更新远程数据
        :param key: 键
        :param value: 值
        :return: ApiResult 对象
        """
        param = {
            "key": key,
            "value": value
        }
        httpResult = self.__httpPost("/api/consumer/remote/updateRemoteData", param)

        # 处理httpResult可能为None的情况
        if httpResult is None:
            return ApiResult(
                code=-1,
                msg="与服务器通讯失败",
                success=False
            )

        result = ApiResult(
            code=int(httpResult["code"]),
            msg=httpResult["msg"],
            success=httpResult["success"]
        )
        return result
