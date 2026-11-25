"""启动提示（launcher._Splash）自检。打包前跑一遍：
    python tools/_selfcheck_splash.py

覆盖六项，任一项失败即抛 AssertionError：
1. 预乘不变量：提交给 UpdateLayeredWindow 的像素必须 RGB <= alpha
2. 投影是纯黑：胶囊外的 RGB 必须为 0，否则会变成"一片白框"
3. 重复渲染幂等：连画 200 帧不能越来越暗（二次预乘会累积）
4. 动画在跑：圆弧像素随时间变化
5. 位置与文案：屏幕正中、文案固定
6. 等待主窗口：窗口晚出现要等着；对方 UI 卡死不能把启动器拖住
"""
import ctypes
import sys
import threading
import time
from ctypes import wintypes as wt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

u = ctypes.windll.user32
k = ctypes.windll.kernel32


def _buf(s):
    return ctypes.string_at(s._bits.value, s.WIDTH * s.HEIGHT * 4)


def check_premultiply(s):
    raw = _buf(s)
    over = worst = dirty = 0
    for i in range(0, len(raw), 4):
        m = max(raw[i], raw[i + 1], raw[i + 2])
        a = raw[i + 3]
        if a == 0 and m:
            dirty += 1
        if m > a:
            over += 1
            worst = max(worst, m - a)
    assert over == 0, "有 %d 个像素 RGB>alpha（最大超出 %d），会出现亮框" % (over, worst)
    assert dirty == 0, "有 %d 个 alpha=0 的像素带颜色" % dirty
    print("[1] 预乘不变量 OK")


def check_shadow_black(s):
    raw = _buf(s)
    w = s.WIDTH
    bad = 0
    for y in range(s.MARGIN - 2):
        for x in range(w):
            i = (y * w + x) * 4
            if raw[i + 3] and max(raw[i], raw[i + 1], raw[i + 2]):
                bad += 1
    assert bad == 0, "投影区有 %d 个非黑像素（会发亮）" % bad
    print("[2] 投影纯黑 OK")


def check_idempotent(s):
    first = _buf(s)
    for _ in range(200):
        s._render()
    last = _buf(s)
    diff = sum(1 for a, b in zip(first, last) if a != b)
    # 只允许圆弧所在区域变化（r=10 + 3px 内边距 ≈ 26x26 像素）
    assert diff < 26 * 26 * 4, "重复渲染有 %d 字节差异，疑似二次预乘累积" % diff
    print("[3] 重复渲染幂等 OK（差异 %d 字节）" % diff)


def check_animation(s):
    a = _buf(s)
    time.sleep(0.4)
    s._render()
    b = _buf(s)
    diff = sum(1 for x, y in zip(a, b) if x != y)
    assert diff > 0, "圆弧没有动，动画失效"
    print("[4] 圆弧动画 OK（变化 %d 字节）" % diff)


def check_geometry(s):
    r = wt.RECT()
    u.GetWindowRect(s.hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    assert (w, h) == (s.WIDTH, s.HEIGHT), "窗口尺寸 %dx%d 不对" % (w, h)
    assert abs(r.left - (sw - w) // 2) <= 1, "水平未居中"
    assert abs(r.top - (sh - h) // 2) <= 1, "垂直未居中"
    assert s.text == "正在启动中，请稍等！", "文案被改成了 %r" % s.text
    print("[5] 位置/文案 OK（屏幕 %dx%d 居中）" % (sw, sh))


def check_wait_window():
    procs = []

    def spawn(title, pump, delay, box, stop):
        time.sleep(delay)
        proc = launcher.WNDPROC(lambda h, m, w, l: u.DefWindowProcW(h, m, w, l))
        procs.append(proc)
        hinst = k.GetModuleHandleW(None)
        wc = launcher.WNDCLASSW()
        wc.lpfnWndProc = proc
        wc.hInstance = hinst
        wc.lpszClassName = "SelfCheckWnd"
        u.RegisterClassW(ctypes.byref(wc))
        box["hwnd"] = u.CreateWindowExW(
            0, "SelfCheckWnd", title, launcher.WS_POPUP | launcher.WS_VISIBLE,
            100, 100, 480, 560, None, None, hinst, None)
        if pump:
            msg = wt.MSG()
            while not stop.is_set():
                while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.02)
        else:
            stop.wait(60)          # 不泵消息 = UI 线程卡死

    # 场景 A：窗口 3 秒后才出现，提示要一直留着
    s1 = launcher._Splash()
    s1.show()
    box, stop = {}, threading.Event()
    threading.Thread(target=spawn, args=("抖鲸私信助手", True, 3.0, box, stop),
                     daemon=True).start()
    t0 = time.monotonic()
    ok = launcher._wait_main_window(s1, 10.0)
    used = time.monotonic() - t0
    assert ok and 2.5 < used < 5.0, "窗口晚出现时等待行为不对：ok=%s 用了 %.1fs" % (ok, used)
    assert s1.hwnd, "等待期间提示窗被提前关掉了"
    if box.get("hwnd"):
        u.DestroyWindow(box["hwnd"])
    stop.set()
    s1.close()
    time.sleep(0.2)

    # 场景 B：窗口在但 UI 线程卡死，不能把启动器一起拖住
    s2 = launcher._Splash()
    s2.show()
    box2, stop2 = {}, threading.Event()
    threading.Thread(target=spawn, args=("卡死窗口", False, 0.5, box2, stop2),
                     daemon=True).start()
    t0 = time.monotonic()
    ok2 = launcher._wait_main_window(s2, 2.0)
    used2 = time.monotonic() - t0
    assert not ok2 and used2 < 4.0, "对方 UI 卡死时把启动器拖住了：%.1fs" % used2
    if box2.get("hwnd"):
        u.DestroyWindow(box2["hwnd"])
    stop2.set()
    s2.close()
    print("[6] 等待主窗口 OK（晚出 3.5s 等到了；卡死窗口不阻塞，%.1fs 放行）" % used2)


def main():
    s = launcher._Splash()
    s.show()
    for _ in range(10):
        s.pump(0.02)
    check_premultiply(s)
    check_shadow_black(s)
    check_idempotent(s)
    check_animation(s)
    check_geometry(s)
    s.close()
    check_wait_window()
    print("ALL_SPLASH_CHECKS_PASSED")


if __name__ == "__main__":
    main()
