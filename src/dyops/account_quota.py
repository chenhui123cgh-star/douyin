"""账号级频率配额：把「单个账号单位时间内做多少次」收敛到一处。

为什么要这一层：抖音 PC 端的风控主要看「频率与行为」，不是 canvas 指纹。两款参考
软件里，迪迦把「3 次 / 11 分钟、并发 1」写死在任务启动处，它的采集日志里 9 个文件
「验证 / captcha / 滑动」出现 0 次；挖客云反过来，要靠重度指纹伪造来换。所以这里
跟迪迦那条路：先管住频率。

计数复用 ``account_usage_events`` 表（按 ``account_id + task_type`` 滚动窗口），
过期的行不参与计数也不需要定时清理。窗口参数一律「上限 + 分钟」，上限 0 表示不限。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

# ---------------------------------------------------------------- 任务类型

#: 视频采集（关键词搜索）。沿用既有字符串，历史记录不迁移。
KEYWORD_VIDEO = "keyword_video"

#: 私信：按「实际发出的一条」计数。
PRIVATE_MESSAGE_SEND = "private_message_send"

#: 养号：按「启动一次养号」计数（单次养号内部刷多少条由 video_limit 管）。
NURTURE_RUN = "nurture_run"

# ---------------------------------------------------------------- 出厂窗口

#: 私信默认间隔是 30~90 秒（约 1 分钟 1 条），正常配置碰不到 60 条 / 30 分钟；
#: 它拦的是「把间隔改成 1 秒」或「反复重启任务」这类突发。
DEFAULT_PRIVATE_MESSAGE_WINDOW = (60, 30)

#: 养号一次通常十几分钟到半小时，正常一天 1~3 次；4 次 / 60 分钟只拦重启打转。
DEFAULT_NURTURE_WINDOW = (4, 60)

#: 参考实现的口径，仅用于文档与提示文案对照。
REFERENCE_WINDOW = (3, 11)


def _as_int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def window_from_config(config, default: Tuple[int, int]) -> Tuple[int, int]:
    """从任务配置读 (上限, 窗口分钟)；缺键或非法值用出厂值，上限 0 表示不限。"""
    config = config or {}
    maximum = _as_int(config.get("account_window_max", default[0]), default[0])
    minutes = _as_int(config.get("account_window_minutes", default[1]), default[1])
    return max(0, maximum), max(0, minutes)


def seconds_until(available_at: Optional[str], now: Optional[datetime] = None) -> float:
    """距离配额释放还有多少秒；解析失败或已过期都返回 0。"""
    if not available_at:
        return 0.0
    try:
        target = datetime.fromisoformat(str(available_at))
    except (TypeError, ValueError):
        return 0.0
    if target.tzinfo is None:
        current = now or datetime.now()
    else:
        current = now or datetime.now(target.tzinfo)
    return max(0.0, (target - current).total_seconds())


def describe_wait(seconds: float) -> str:
    """把等待秒数说成人话：``25 分 12 秒`` / ``1 小时 3 分``。"""
    total = int(round(max(0.0, float(seconds))))
    if total < 60:
        return "{} 秒".format(total)
    minutes, second = divmod(total, 60)
    if minutes < 60:
        return "{} 分 {} 秒".format(minutes, second) if second else "{} 分钟".format(minutes)
    hours, minute = divmod(minutes, 60)
    return "{} 小时 {} 分".format(hours, minute) if minute else "{} 小时".format(hours)


def describe_release(available_at: Optional[str]) -> str:
    """把配额释放时间换成操作员本地时间：``14:05:30``。"""
    if not available_at:
        return ""
    try:
        moment = datetime.fromisoformat(str(available_at))
    except (TypeError, ValueError):
        return str(available_at)
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%H:%M:%S")


def describe_window(window: Tuple[int, int]) -> str:
    maximum, minutes = window
    if maximum <= 0 or minutes <= 0:
        return "不限"
    return "{} 次 / {} 分钟".format(maximum, minutes)
