"""编译 native/dyops_gate.c 成 dyops_gate64.dll。

用法（项目根目录）：
    python native/build_gate.py            # 只编译
    python native/build_gate.py --vmp      # 编译后用 VMProtect 加壳

加壳这一步是重点：C 源码里的 VMProtectBeginUltra / VMProtectEnd 标记会让
VMP 把「密钥派生 + AES-GCM 解密 + 反调试 + .text 自检」整段虚拟化。上一版
只对 exe 做了压缩，<Procedures /> 是空的，等于没加——标记写在源码里就不
依赖 Nuitka 的符号表了。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT_DLL = HERE / "dyops_gate64.dll"

# gcc 和 VMP 对中文路径都不稳（项目路径就是中文），统一在纯 ASCII 目录里干活，
# 最后把产物复制回来。打包脚本把源码同步到 E:\dyops_build 也是同一个原因。
WORK = Path(os.environ.get("TEMP", r"C:\Windows\Temp")) / "dyops_native"

GCC_CANDIDATES = [
    r"C:\Users\HP\msys64\msys64\mingw64\bin\gcc.exe",
    r"C:\msys64\mingw64\bin\gcc.exe",
]

VMP_DIR = Path(r"C:\Program Files\VMProtect Ultimate")
VMP_CON = VMP_DIR / "VMProtect_Con.exe"
VMP_INCLUDE = VMP_DIR / "Include" / "C"
# 注意：Lib\Windows\MinGW\VMProtectSDK64.a 实测是 32 位（pe-i386）归档，
# 64 位必须链接 MSVC 的 VMProtectSDK64.lib，mingw 的 ld 能直接吃 COFF 导入库。
VMP_IMPORT_LIB = VMP_DIR / "Lib" / "Windows" / "VMProtectSDK64.lib"
VMP_PROJECT = HERE / "dyops_gate64.vmp"

# 密钥清单由 tools/build_selector_tables.py 生成，一行一期：``期号,16进制密钥``。
# 编译前转成 C 数组编进 DLL —— 这样密钥不进任何明文配置文件，抓包也拿不到。
KEY_LIST = ROOT / "build_out" / "selector_keys.txt"
# 远程关键选择器专用的固定密钥（与期轮换无关，改版重新加密时才需要换）
REMOTE_SLOT_KEY = ROOT / "build_out" / "remote_slot.key"


def _read_remote_slot_key() -> bytes:
    """取远程关键选择器专用密钥的 32 字节种子；没有就生成一个。"""
    if REMOTE_SLOT_KEY.exists():
        text = REMOTE_SLOT_KEY.read_text(encoding="utf-8").strip()
        if len(text) == 64:
            try:
                return bytes.fromhex(text)
            except ValueError:
                pass
    import secrets

    seed = secrets.token_bytes(32)
    REMOTE_SLOT_KEY.parent.mkdir(parents=True, exist_ok=True)
    REMOTE_SLOT_KEY.write_text(seed.hex() + "\n", encoding="utf-8")
    print("已生成远程关键项专用密钥 -> {}".format(REMOTE_SLOT_KEY))
    return seed


def write_period_keys() -> int:
    """把密钥清单写成 period_keys.h，返回槽位数（0 表示没有清单）。"""
    WORK.mkdir(parents=True, exist_ok=True)
    target = WORK / "period_keys.h"

    seeds = []
    if KEY_LIST.exists():
        for line in KEY_LIST.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            _period, _, key_hex = line.partition(",")
            key_hex = key_hex.strip()
            if len(key_hex) != 64:
                continue
            try:
                seeds.append(bytes.fromhex(key_hex))
            except ValueError:
                continue

    seeds.append(_read_remote_slot_key())

    lines = [
        "/* 由 native/build_gate.py 生成，请勿手改、也不要提交到仓库。 */",
        "#ifndef DYOPS_PERIOD_KEYS_H",
        "#define DYOPS_PERIOD_KEYS_H",
        "",
        "#define DYOPS_SLOT_COUNT {}".format(len(seeds) - 1),
        "",
        "static const unsigned char DYOPS_SLOTS[{}][32] = {{".format(len(seeds)),
    ]
    for index, seed in enumerate(seeds):
        body = ", ".join("0x{:02x}".format(b) for b in seed)
        tag = "远程关键项专用" if index == len(seeds) - 1 else "第 {} 期".format(index)
        lines.append("    {{{}}},  /* {} */".format(body, tag))
    lines += ["};", "", "#endif", ""]
    target.write_text("\n".join(lines), encoding="utf-8")
    print("已生成 {}（{} 个期槽 + 1 个远程专用槽）".format(target.name, len(seeds) - 1))
    return len(seeds) - 1


def find_gcc() -> str:
    for path in GCC_CANDIDATES:
        if Path(path).exists():
            return path
    found = shutil.which("gcc")
    if found:
        return found
    raise SystemExit("找不到 gcc，请先装 MSYS2 mingw64")


def compile_dll() -> None:
    gcc = find_gcc()
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "dyops_gate.c", WORK / "dyops_gate.c")
    write_period_keys()
    target = WORK / "dyops_gate64.dll"
    if target.exists():
        target.unlink()

    cmd = [
        gcc,
        "-O2",
        "-shared",
        "-o", str(target),
        "dyops_gate.c",
        "-I", str(VMP_INCLUDE),
        str(VMP_IMPORT_LIB),
        "-lbcrypt",
        "-static-libgcc",
        "-Wall",
    ]
    print("编译：", " ".join(cmd))
    # MSYS2 的 gcc 启动 cc1/ld 时依赖 msys-2.0.dll；PATH 里没有 usr/bin 时
    # 子进程会静默失败（gcc 退出码 1、一个字都不输出），所以显式补上。
    env = dict(os.environ)
    gcc_dir = str(Path(gcc).parent)
    msys_usr = str(Path(gcc).parent.parent.parent / "usr" / "bin")
    env["PATH"] = os.pathsep.join([gcc_dir, msys_usr, env.get("PATH", "")])
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=str(WORK), env=env)
    if proc.stdout.strip():
        print("---- stdout ----")
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print("---- stderr ----")
        print(proc.stderr.strip())
    if proc.returncode != 0:
        raise SystemExit("编译失败，退出码 {}（工作目录 {}）".format(proc.returncode, WORK))
    shutil.copy2(target, OUT_DLL)
    print("已生成 {}（{} 字节）".format(OUT_DLL, OUT_DLL.stat().st_size))


VMP_TEMPLATE = """<?xml version="1.0" encoding="UTF-8" ?>
<Document Version="2">
    <Protection InputFileName="{input}" Options="{options}" VMCodeSectionName=".???" VMComplexity="20">
        <Messages />
        <Folders />
        <Procedures />
        <Objects />
    </Protection>
    {license}
    <DLLBox>
        <Folders />
    </DLLBox>
    <Script />
</Document>
"""


def read_license_manager() -> str:
    """从产品密钥文件读取 LicenseManager 节点，供加壳项目文件引用。

    产品密钥由 VMProtect GUI「文件→保存授权为 vmp」导出，含 RSA 私钥，绝不能入库。
    这里只取 LicenseManager 开标签的属性（ProductCode/PublicExp/PrivateExp/Modulus），
    去掉示例 License 子节点，转成自闭合节点插入加壳项目文件。
    没有产品密钥文件时返回空串（加壳会因静态导入授权 API 而失败，正好兜底）。
    """
    import re

    key_file = ROOT / "build_out" / "product_key.vmp"
    if not key_file.exists():
        return ""
    text = key_file.read_text(encoding="utf-8")
    match = re.search(r"<LicenseManager\b[^>]*?>", text)
    if not match:
        return ""
    tag = match.group(0).rstrip()
    if tag.endswith("/>"):
        return tag
    return tag.rstrip(">") + " />"

# 与 dist_nuitka\run_app.exe.vmp 里的 Options 一致：
# 压缩 + 内存保护 + 导入保护。虚拟化不靠这个位，而是靠 C 源码里的
# VMProtectBeginUltra 标记，加壳时 VMP 会自动识别并生成 VM 段。
VMP_OPTIONS = "332544"


def pack_with_vmp() -> None:
    """原地加壳：把 C 源码里标记过的函数虚拟化。

    项目文件里 <Procedures /> 保持为空是有意的——函数虚拟化由源码标记驱动，
    这样每次重新编译都自动生效，不依赖「在 VMP 界面里按地址挑函数」。
    """
    if not VMP_CON.exists():
        raise SystemExit("找不到 {}".format(VMP_CON))

    WORK.mkdir(parents=True, exist_ok=True)
    raw = WORK / "dyops_gate64_unpacked.dll"
    packed = WORK / "dyops_gate64_packed.dll"
    project = WORK / "dyops_gate64.vmp"
    shutil.copy2(WORK / "dyops_gate64.dll", raw)
    if packed.exists():
        packed.unlink()

    project.write_text(
        VMP_TEMPLATE.format(input=str(raw), options=VMP_OPTIONS,
                            license=read_license_manager()),
        encoding="utf-8",
    )

    cmd = [str(VMP_CON), str(raw), str(packed), "-pf", str(project)]
    print("加壳：", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=str(WORK))
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print("---- stderr ----")
        print(proc.stderr.strip())
    if proc.returncode != 0 or not packed.exists():
        raise SystemExit("VMP 加壳失败（退出码 {}）".format(proc.returncode))

    before = (WORK / "dyops_gate64.dll").stat().st_size
    shutil.copy2(packed, OUT_DLL)
    print("已加壳 {}（{} -> {} 字节）".format(
        OUT_DLL, before, OUT_DLL.stat().st_size))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vmp", action="store_true", help="编译后加壳")
    args = parser.parse_args()
    compile_dll()
    if args.vmp:
        pack_with_vmp()
    return 0


if __name__ == "__main__":
    sys.exit(main())
