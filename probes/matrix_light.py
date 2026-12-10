"""浅色 × 重矩阵渲染门（M78）：视觉轴补档收尾。

M57 落地浅色主题、M59 vislight 验的是默认模板的 12 项像素不变量
——重矩阵（grid_matrix n=100，1203 节点嵌套组合树 + tone 色块
900 徽章）在浅色底上的渲染从未验：tone 混合色判据（M66 深色口径
b>55/b>r+25）在浅色底上是另一套物理（0.25 原色 + 0.75 浅底），
需按浅色口径实测校准。

协议侧：数据源正确性轻验证（开锅合 patch：gm 100 cell、树深 4、
零 error）——主题是 App 概念，server 无关。
App 侧：A2UI_MLIGHT=1 + A2UI_APPEARANCE=light 开锅渲染，快照哨兵
（matrix_light 文件名——旧二进制无此分支必 FAIL 防假门）+ 浅色底
哨兵（右缘背景亮度 >200，深色下 ≈18——口径自证）+ tone 色块
浅色口径双色计数（阈值按实测校准）+ App 存活。

跑法：.venv/bin/python probes/matrix_light.py
输出：reports/matrix_light_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websockets
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8973
FAKE_MODEL_PORT = 8903
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_mlight"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 100


def tree_depth(tree: dict) -> int:
    best = 0
    stack = [(tree, 0)]
    while stack:
        cur, d = stack.pop()
        best = max(best, d)
        for c in cur.get("children", []):
            stack.append((c, d + 1))
    return best


def find_node(tree: dict, nid: str) -> dict | None:
    stack = [tree]
    while stack:
        cur = stack.pop()
        if cur.get("id") == nid:
            return cur
        stack.extend(cur.get("children", []))
    return None


async def protocol_checks() -> tuple[bool, dict]:
    import asyncio

    sid = f"mlt_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "grid_matrix",
                                  "params": {"n": N}}))
        frames = []
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            frames.append(f)
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    if not inits:
        return False, {"checks": {"session_open": False},
                       "open_errors": errors}
    tree = inits[0]["root"]
    for f in frames:
        if f["type"] == "frame.patch":
            apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
    gm = find_node(tree, "gm")
    checks = {
        "session_open": True,
        "outer_grid_100": gm is not None and len(gm.get("children", [])) == N,
        "tree_depth_is_4": tree_depth(tree) == 4,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "matrix_light.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    w, h = img.size
    # 浅色底哨兵（M59 口径）：右缘中段竖条（远离内容卡片）中位亮度
    # >200——深色口径下同位置 ≈18，口径自证（防主题没生效的假门）
    edge = sorted(p[w - 3, y][0] for y in range(80, h - 80, 4))
    bg_med = edge[len(edge) // 2]
    tone = 0
    buckets: dict[tuple[int, int, int], int] = {}
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            key = (r // 32, g // 32, b // 32)
            buckets[key] = buckets.get(key, 0) + 1
            # info 蓝（25% 原色混浅底）/ ok 绿——浅色口径（M78 校准）
            if b > 200 and b > r + 40 and b > g + 15:
                tone += 1
            elif g > 215 and g > r + 25 and g > b + 18:
                tone += 1
    top = sorted(buckets.items(), key=lambda kv: -kv[1])[:8]
    detail = {"snapshot_present": True, "bg_med": bg_med, "tone_px": tone,
              "top_colors": [f"#{r * 32:3d},{g_ * 32:3d},{b_ * 32:3d}:{n}"
                             for (r, g_, b_), n in top]}
    return bg_med > 200 and tone >= 3000, detail


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "浅色矩阵不调模型。",
                               _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_matrix_light.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mlt] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_MLIGHT="1",
                   A2UI_APPEARANCE="light",
                   A2UI_MATRIX_ROWS=str(N),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 1203 节点浅色渲染余量
        ok_app, appd = app_checks()
        alive = app.poll() is None
    finally:
        if app is not None:
            app.terminate()
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        fake.server_close()
        log.close()

    checks = {**proto["checks"],
              "app_alive": alive,
              "app_snapshot_present": appd.get("snapshot_present", False),
              "light_bg_applied": appd.get("bg_med", 0) > 200,
              "app_content_rendered": ok_app}
    ok = ok_proto and ok_app and alive
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks,
              "detail": {"bg_med": appd.get("bg_med"),
                         "tone_px": appd.get("tone_px", 0),
                         "top_colors": appd.get("top_colors", [])}}
    out = Path("reports") / f"matrix_light_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[mlt] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"bg_med={appd.get('bg_med')} tone_px={appd.get('tone_px', 0)}")
    for c in appd.get("top_colors", []):
        print(f"  color {c}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
