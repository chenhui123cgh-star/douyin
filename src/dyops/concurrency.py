"""多账号并行执行器。

为什么需要：自动回复一轮里绝大部分时间花在「等」上 —— 等页面加载、等发送回显、
等账号间隔。串行跑 N 个账号就是把这些等待叠加 N 次。把账号分给几条独立通道同时
跑，总耗时接近「最长那条通道」而不是「所有账号之和」。

关键约束（踩过坑，不能想当然）：
- Playwright 的 sync API 绑定线程，**一个 Browser 实例不能跨线程用**。所以每个
  通道必须自己 `with transport:` 起一套 playwright + 浏览器，不能共用。
- 同一账号在一个任务里只会被分到一条通道（round-robin 分桶），不会自己跟
  自己抢同一个会话。
- 数据库是 sqlite，多线程写会撞锁；`Database._auto_commit` 已有「只读/被锁/忙」
  重试，这里不再额外加锁，避免把并发变成串行。
"""
from __future__ import annotations

import threading
from typing import Callable, Dict, Iterable, List, Optional

# 汇总时 state 的优先级：越靠后越"差"，合并取最差的，避免"部分失败"被写成完成
# live_skipped / skipped 表示「这轮没做成但不是故障」，排在 completed 之后。
# attention 表示「需要人工关注」，比 stopped 更接近失败；未知状态按最差处理，
# 否则某个通道返回了新状态（如 attention）会被合并成 completed。
_STATE_ORDER = {
    "completed": 0, "live_skipped": 1, "skipped": 1,
    "partial": 2, "stopped": 3, "attention": 3, "failed": 4,
}

# 并行通道 join 兜底：单通道卡死时最多等这么久，超时记异常收尾。
CHANNEL_JOIN_TIMEOUT = 1800


def split_round_robin(jobs: List[Dict], channels: int) -> List[List[Dict]]:
    """把作业按轮转分到若干通道，保证通道之间数量最多差 1。"""
    jobs = list(jobs)
    count = max(1, min(int(channels or 1), len(jobs))) if jobs else 1
    buckets: List[List[Dict]] = [[] for _ in range(count)]
    for index, job in enumerate(jobs):
        buckets[index % count].append(job)
    return buckets


def _merge_stats(results: Iterable[Dict]) -> Dict[str, object]:
    """合并各通道统计：数值相加，state 取最差的那个。"""
    merged: Dict[str, object] = {}
    worst = "completed"
    for stats in results:
        if not isinstance(stats, dict):
            continue
        for key, value in stats.items():
            if key == "state":
                state = str(value or "completed")
                if _STATE_ORDER.get(state, 4) > _STATE_ORDER.get(worst, 0):
                    worst = state
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                merged[key] = merged.get(key, 0) + value
            elif key not in merged or merged.get(key) in (None, ""):
                merged[key] = value
    merged["state"] = worst
    return merged


def run_in_channels(
    jobs: List[Dict],
    make_runner: Callable[[], object],
    channels: int,
    stop_event: threading.Event,
    progress: Callable[[str], None] | None = None,
    join_timeout: Optional[float] = CHANNEL_JOIN_TIMEOUT,
) -> Dict[str, object]:
    """按 channels 条通道并行跑 jobs；每条通道用自己的 runner（内含独立浏览器）。

    make_runner() 返回的对象需要有 `run(jobs, stop_event, progress)` 方法，
    并且自己在内部负责开启/关闭浏览器（项目里的 Runner 都是 `with self.transport:`）。

    join_timeout：等待通道结束的总时长上限。
    - 采集类短任务用默认 1800 秒，卡死时能收尾；
    - 自动回复/养号是常驻长跑任务，必须传 None：不限总时长，靠 stop_event 停止，
      否则跑满 30 分钟就会被当成「卡死」强行放弃（实测 14:48 两条通道就是这么被砍的）。
    """
    jobs = list(jobs)
    if not jobs:
        return {}
    buckets = split_round_robin(jobs, channels)
    if len(buckets) <= 1:
        return make_runner().run(jobs, stop_event, progress) or {}

    if progress:
        progress("并行模式：{} 个账号分给 {} 条通道同时跑".format(len(jobs), len(buckets)))

    results: List[Dict] = []
    errors: List[str] = []
    lock = threading.Lock()

    def worker(bucket: List[Dict]) -> None:
        name = "、".join(str(job.get("account_name") or "") for job in bucket)
        try:
            stats = make_runner().run(bucket, stop_event, progress) or {}
        except Exception as error:  # noqa: BLE001 - 单通道异常不拖垮其它通道
            detail = str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__
            with lock:
                errors.append("{}：{}".format(name, detail))
            stats = {"state": "failed"}
        with lock:
            results.append(stats)

    threads = [
        threading.Thread(target=worker, args=(bucket,), name="dyops-channel-{}".format(i), daemon=True)
        for i, bucket in enumerate(buckets)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        # 通道线程无限等待会让「停止」失效：某通道浏览器卡死时整个任务挂住。
        # 超时后放弃等待并把该通道记成异常，至少让任务能收尾。
        if join_timeout is None:
            # 长跑任务：不限总时长；用户点停止后给 30 秒收尾窗口，仍不退才记异常。
            while thread.is_alive():
                thread.join(timeout=1.0)
                if stop_event.is_set():
                    thread.join(timeout=30)
                    break
        else:
            thread.join(timeout=join_timeout)
        if thread.is_alive():
            with lock:
                errors.append("{}：超过 {} 秒未结束，已放弃等待".format(
                    thread.name,
                    "停止后 30" if join_timeout is None else join_timeout,
                ))

    if errors and progress:
        for line in errors:
            progress("通道异常 —— " + line)
    merged = _merge_stats(results)
    if errors:
        merged["state"] = "failed"
    return merged
