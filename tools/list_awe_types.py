"""列出抓到的所有消息 JSON，按 aweType 归类，找出 app 端发来的分享卡片。"""
import glob
import json
import os

DIR = r"E:\逆向一切\cases\wakeyun-re-2026-10-28\reports\diag\card-sample3"


def iter_json(buffer: bytes):
    """扫描所有以 {" 开头的 JSON 块（粗粒度，够用）。"""
    index = 0
    while True:
        start = buffer.find(b'{"', index)
        if start < 0:
            return
        depth = 0
        in_string = False
        escape = False
        end = -1
        for pos in range(start, len(buffer)):
            char = buffer[pos:pos + 1]
            if in_string:
                if escape:
                    escape = False
                elif char == b"\\":
                    escape = True
                elif char == b'"':
                    in_string = False
                continue
            if char == b'"':
                in_string = True
            elif char == b"{":
                depth += 1
            elif char == b"}":
                depth -= 1
                if depth == 0:
                    end = pos
                    break
        if end < 0:
            return
        yield buffer[start:end + 1]
        index = end + 1


seen = set()
for path in sorted(glob.glob(os.path.join(DIR, "*.bin"))):
    data = open(path, "rb").read()
    if not data.startswith(b"\x08") and b'"aweType"' not in data:
        pass
    for block in iter_json(data):
        if b'"aweType"' not in block:
            continue
        try:
            payload = json.loads(block.decode("utf-8", "replace"))
        except Exception:
            continue
        awe = payload.get("aweType")
        item = payload.get("itemId") or ""
        title = payload.get("content_title") or payload.get("text") or ""
        key = (awe, str(item), str(title)[:30])
        if key in seen:
            continue
        seen.add(key)
        print("aweType={!s:>5} | itemId={} | 字段数={} | 内容={}".format(
            awe, item or "-", len(payload), str(title)[:40]))
        if awe not in (0, 700):
            print("     键:", sorted(payload.keys())[:20])
