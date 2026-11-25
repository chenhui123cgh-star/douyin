"""ed25519_pure 的正确性验证：以 cryptography 为基准做差分测试。

跑法：python tools/_test_ed25519.py
全绿才允许用它替换启动器里的 cryptography。
"""

import base64
import hashlib
import os
import random
import sys
import time
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))

import ed25519_pure  # noqa: E402

from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  PASS  %s" % name)
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAILS.append(name)


def ref_verify(pk, sig, msg):
    try:
        Ed25519PublicKey.from_public_bytes(pk).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def main():
    random.seed(20261124)

    # ---------- 1. 随机差分：合法签名 ----------
    n_valid = 1000
    print("[1] 随机密钥/消息，合法签名必须两边都通过（%d 组）" % n_valid)
    pairs = []
    bad = 0
    for _ in range(n_valid):
        sk = Ed25519PrivateKey.generate()
        pk = sk.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        msg = bytes(random.getrandbits(8) for _ in range(random.randint(0, 200)))
        sig = sk.sign(msg)
        pairs.append((pk, sig, msg))
        if not (ed25519_pure.verify(pk, sig, msg) and ref_verify(pk, sig, msg)):
            bad += 1
    check("合法签名全通过", bad == 0, "失败 %d 组" % bad)

    # ---------- 2. 篡改签名 ----------
    print("[2] 签名翻转 1 bit，两边都必须拒绝（300 组）")
    bad = 0
    for pk, sig, msg in random.sample(pairs, 300):
        i = random.randrange(len(sig))
        bad_sig = bytearray(sig)
        bad_sig[i] ^= 1 << random.randrange(8)
        a = ed25519_pure.verify(pk, bytes(bad_sig), msg)
        b = ref_verify(pk, bytes(bad_sig), msg)
        if a or b or a != b:
            bad += 1
    check("篡改签名被拒", bad == 0, "不一致 %d 组" % bad)

    # ---------- 3. 篡改消息 ----------
    print("[3] 消息翻转 1 bit，两边都必须拒绝（300 组）")
    bad = 0
    for pk, sig, msg in random.sample(pairs, 300):
        if not msg:
            msg = b"\x00"
        bad_msg = bytearray(msg)
        i = random.randrange(len(bad_msg))
        bad_msg[i] ^= 1 << random.randrange(8)
        a = ed25519_pure.verify(pk, sig, bytes(bad_msg))
        b = ref_verify(pk, sig, bytes(bad_msg))
        if a or b or a != b:
            bad += 1
    check("篡改消息被拒", bad == 0, "不一致 %d 组" % bad)

    # ---------- 4. 非法 / 边界输入，行为必须与基准一致 ----------
    print("[4] 非法与边界编码，结果必须与基准一致")
    L = 2 ** 252 + 27742317777372353535851937790883648493
    P = 2 ** 255 - 19
    pk0, sig0, msg0 = pairs[0]
    edge = {
        "全零公钥": (b"\x00" * 32, sig0, msg0),
        "全零签名": (pk0, b"\x00" * 64, msg0),
        "全 FF 签名": (pk0, b"\xff" * 64, msg0),
        "S = L": (pk0, sig0[:32] + L.to_bytes(32, "little"), msg0),
        "S = P": (pk0, sig0[:32] + P.to_bytes(32, "little"), msg0),
        "y 非规范(>=p) 公钥": (P.to_bytes(32, "little"), sig0, msg0),
        "签名长度 63": (pk0, sig0[:63], msg0),
        "公钥长度 31": (pk0[:31], sig0, msg0),
        "空消息合法": (pk0,) + (sig0, b""),
    }
    bad = 0
    for name, (pk, sig, msg) in edge.items():
        a = ed25519_pure.verify(pk, sig, msg)
        b = ref_verify(pk, sig, msg)
        print("      %-22s 纯Python=%-5s 基准=%-5s" % (name, a, b))
        if a != b:
            bad += 1
    check("边界输入行为一致", bad == 0, "不一致 %d 项" % bad)

    # ---------- 5. 真实发布包 ----------
    print("[5] 真实发布包验签（必须与基准一致且通过）")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pub_b64 = "R/GhqVBSnAiCUciQz1NqTnMJ72NWokT/EGQ+uEvvt/8="
    candidates = [
        os.path.join(root, "dist_nuitka", "抖鲸私信助手.exe"),
        os.path.join(os.path.expanduser("~"), "Desktop", "抖鲸私信助手.exe"),
    ]
    real_ok = False
    for exe in candidates:
        if not os.path.exists(exe):
            print("      跳过（不存在）: %s" % exe)
            continue
        try:
            with zipfile.ZipFile(exe) as z:
                sig = base64.b64decode(z.read("_release.sig"))
                payload = z.read("run_app.exe")
        except Exception as error:  # noqa: BLE001
            print("      读包失败 %s: %s" % (exe, error))
            continue
        digest = hashlib.sha256(payload).digest()
        pk = base64.b64decode(pub_b64)
        t0 = time.monotonic()
        a = ed25519_pure.verify(pk, sig, digest)
        dt = (time.monotonic() - t0) * 1000
        b = ref_verify(pk, sig, digest)
        print("      %s\n        纯Python=%s 基准=%s 耗时=%.0fms payload=%.1fMB"
              % (os.path.basename(exe), a, b, dt, len(payload) / 1048576.0))
        if not (a and b):
            bad += 1
        # 篡改载荷后必须失败
        tampered = bytearray(digest)
        tampered[0] ^= 0x01
        if ed25519_pure.verify(pk, sig, bytes(tampered)) or ref_verify(pk, sig, bytes(tampered)):
            print("      !! 篡改载荷竟然通过")
            bad += 1
        else:
            print("        篡改载荷 → 两边均拒绝")
        real_ok = real_ok or (a and b)
    check("真实发布包通过且与基准一致", real_ok and bad == 0)

    # ---------- 6. 用私钥签一段数据，两种实现对比 ----------
    print("[6] 用仓库私钥签名任意数据，两边结果一致")
    key_path = os.path.join(root, "data", "release_signing_key.pem")
    if os.path.exists(key_path):
        with open(key_path, "rb") as fh:
            sk = serialization.load_pem_private_key(fh.read(), password=None)
        pk = sk.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        ok = True
        for _ in range(50):
            msg = os.urandom(random.randint(0, 500))
            sig = sk.sign(msg)
            if not (ed25519_pure.verify(pk, sig, msg) and ref_verify(pk, sig, msg)):
                ok = False
        check("仓库私钥签名可验", ok)
    else:
        print("      跳过：找不到 %s" % key_path)

    print("")
    if FAILS:
        print("结果：%d 项失败 → %s" % (len(FAILS), ", ".join(FAILS)))
        return 1
    print("结果：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
