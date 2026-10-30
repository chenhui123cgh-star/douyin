"""机器配置检测：给「同时开几个账号」一个靠谱的推荐值。

为什么要它：自动回复/养号每个并行通道都要开一个独立的无头 Chromium（Playwright
的 sync API 绑线程，不能共用浏览器实例），单个实例常驻约 500~800MB。开太多会
把内存吃满导致整机卡死、页面加载超时，反而更慢。所以按「物理内存 + CPU 核数」
给出保守的推荐值，让用户在系统设置里一眼选到安全的数。
"""
from __future__ import annotations

import os
from typing import Dict

# 单个无头 Chromium + 抖音页面的大致常驻内存（MB）。实测 700~1000：
# 抖音页面本身很重（视频缓存、DOM 树），加上 Chromium 多进程模型，取 900 偏保守。
_PER_BROWSER_MB = 1000
# 留给系统 / 其他程序的余量比例（Windows 自身就要 2~3GB）
_RESERVED_RATIO = 0.55
# 自动回复轻量（主要是轮询等待），最多 4 路；养号要解码视频，最多 3 路。
_MAX_AUTO_REPLY = 4
_MAX_NURTURE = 3


def total_memory_mb() -> int:
    """物理内存总量（MB）；取不到就返回 0（调用方回退到保守默认值）。"""
    try:  # Windows
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullTotalPhys / (1024 * 1024))
    except Exception:
        pass
    try:  # POSIX
        page = os.sysconf("SC_PAGE_SIZE")
        pages = os.sysconf("SC_PHYS_PAGES")
        return int(page * pages / (1024 * 1024))
    except Exception:
        return 0


def cpu_cores() -> int:
    return max(1, int(os.cpu_count() or 1))


def describe() -> Dict[str, object]:
    """返回 {memory_mb, memory_gb, cores, memory_text}。"""
    mem = total_memory_mb()
    return {
        "memory_mb": mem,
        "memory_gb": round(mem / 1024.0, 1) if mem else 0.0,
        "cores": cpu_cores(),
        "memory_text": "{} GB".format(round(mem / 1024.0, 1)) if mem else "未知",
    }


def recommend_auto_reply() -> int:
    """自动回复推荐并发：轻量轮询，主要吃「等间隔」，可以开得比养号多。

    取「可用内存能撑住的浏览器数」与「CPU 核数 - 1」的较小值，夹在 1~4。
    """
    info = describe()
    mem = int(info["memory_mb"]) or 8192
    cores = int(info["cores"])
    usable = mem * (1.0 - _RESERVED_RATIO)
    by_mem = int(usable // _PER_BROWSER_MB)
    by_cpu = max(1, cores - 1)
    value = min(by_mem, by_cpu, _MAX_AUTO_REPLY)
    return max(1, value)


def recommend_nurture() -> int:
    """养号推荐并发：视频解码吃 CPU，所以按「核数一半」卡得更紧，上限 3。"""
    info = describe()
    mem = int(info["memory_mb"]) or 8192
    cores = int(info["cores"])
    usable = mem * (1.0 - _RESERVED_RATIO)
    by_mem = int(usable // (_PER_BROWSER_MB * 1.5))  # 视频解码额外占内存
    by_cpu = max(1, cores // 2)
    value = min(by_mem, by_cpu, _MAX_NURTURE)
    return max(1, value)


def summary_text() -> str:
    """给界面显示的一行说明：机器配置 + 推荐并发。"""
    info = describe()
    return (
        "本机：{} 内存 · {} 核 CPU　→　推荐 自动回复 {} 路、养号 {} 路并行".format(
            info["memory_text"], info["cores"],
            recommend_auto_reply(), recommend_nurture(),
        )
    )
