"""重 grid 门槛（M66）：component_gallery n=500。

App 的 gridView 是非 lazy 嵌套 VStack/HStack（ForEach 全量建视图），
500 徽章 ×3 列 + 500 行文本的「杂而宽」大树（≠ dir_inventory 的
深而窄行列表）是渲染路径的真实风险点——本门把它量出来。

协议侧：树 500+500 组件节点 + apply p95 <8ms + seq 连续 + 零 error。
App 侧：A2UI_GALLERYTEST=1 + A2UI_GALLERY_ROWS=500 开锅，
截图存在 + 徽章 tone 色块像素 ≥3000（隔行采样，屏上真有大批徽章
而非空壳）+ App 存活。快照缺失哨兵防空洞（M59 教训）。

判据选型：首版用奶油白文字像素 ≥1000 是错的——n=500 首屏只有
~30 行短徽章（白字 114），反而比 n=6 的 3 行长文本（白字 827）少。
改为数徽章 tone 色块（info 蓝/ok 绿 @25% opacity 混合色）：n=500
实测 8827 vs n=6 786（11 倍区分度），阈值 3000 居中——旧二进制
（不读 A2UI_GALLERY_ROWS，渲染 n=6）tone_px=786 仍 FAIL，红测口径
不变。

M99：浅色档下同门（浅色轴第 4 形态——默认 M59 / 宽嵌套 M78 /
宽 × 深 M92 之后的重 grid 口径）。第二参 light：env 加
A2UI_APPEARANCE=light；判据换浅色口径——右缘底亮 bg_med>200
（M92 口径，深色下 ≈18 必 FAIL 即哨兵）+ 深字 + 浅色 tone
（混合色在浅底上 b>200 b>r+40 b>g+15 等，阈值实测校准）。

跑法：.venv/bin/python probes/gallery_heavy.py [light]
输出：reports/gallery_heavy_<ts>.json / gallery_light_<ts>.json
"""
from __future__ import annotations

import copy
import gc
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
HOST_PORT = 8967
FAKE_MODEL_PORT = 8895
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_gallery_heavy"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 500
LIGHT = len(sys.argv) > 1 and sys.argv[1] == "light"


def count_nodes(tree: dict) -> int:
    return 1 + sum(count_nodes(c) for c in tree.get("children", []))


def find_node(tree: dict, nid: str) -> dict | None:
    if tree["id"] == nid:
        return tree
    for c in tree.get("children", []):
        n = find_node(c, nid)
        if n:
            return n
    return None


async def protocol_checks() -> tuple[bool, dict]:
    import asyncio
    import statistics

    sid = f"s_heavy_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "component_gallery",
                                  "params": {"n": N}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=3.0)))
            except (asyncio.TimeoutError, TimeoutError):
                break
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    if not inits:
        return False, {"checks": {"session_open": False},
                       "open_errors": errors}
    tree = inits[0]["root"]
    seqs = []
    timings = []
    gc_was = gc.isenabled()
    gc.disable()   # 小样本 p95 会被单次 GC 打爆（fps_5000 同款教训）
    try:
        for f in frames:
            if f["type"] != "frame.patch":
                continue
            seqs.append(f["seq"])
            ops = sanitize_patch(f["ops"])
            best = None
            for _ in range(3):   # 确定性纯计算：重放 3 遍取 min
                base = copy.deepcopy(tree)
                t0 = time.perf_counter()
                apply_patch(base, ops, copy_tree=False)
                ms = (time.perf_counter() - t0) * 1000
                best = ms if best is None or ms < best else best
            timings.append(best)
            apply_patch(tree, ops, copy_tree=False)
    finally:
        if gc_was:
            gc.enable()
    timings.sort()
    p95 = timings[int(len(timings) * 0.95)] if timings else 999
    nodes = count_nodes(tree)
    checks = {
        "session_open": True,
        "grid_500": find_node(tree, "gb_499") is not None,
        "list_500": find_node(tree, "lt_499") is not None,
        "tree_nodes_ge_1000": nodes >= 1000,
        "apply_p95_lt_8ms": p95 < 8,
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks, "n_patches": len(seqs),
                                  "tree_nodes": nodes, "apply_p95_ms": p95}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "gallery_full.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    w, h = img.size
    tone = 0
    dark_px = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if LIGHT:
                if b > 200 and b > r + 40 and b > g + 15:   # info 蓝 浅底混合
                    tone += 1
                elif g > 200 and g > r + 40 and g > b + 15:  # ok 绿 浅底混合
                    tone += 1
                elif r < 100 and g < 100 and b < 100:      # 浅底深字
                    dark_px += 1
            else:
                if b > 55 and b > r + 25 and b > g + 18:      # info 蓝（25% 混合）
                    tone += 1
                elif g > 55 and g > r + 20 and g > b + 15:    # ok 绿（25% 混合）
                    tone += 1
    if LIGHT:
        # M99 浅色口径：底亮哨兵（深色下 ≈18 必 FAIL）+ tone + 深字
        # （阈值实测校准）
        bg_med = sorted(p[w - 3, y][0]
                        for y in range(80, h - 80, 4))[((h - 160) // 4) // 2]
        ok = bg_med > 200 and tone >= 2000 and dark_px >= 80
        return ok, {"snapshot_present": True, "tone_px": tone,
                    "bg_med": bg_med, "dark_px": dark_px}
    return tone >= 3000, {"snapshot_present": True, "tone_px": tone}


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "重 grid 不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_gallery_heavy.log", "w")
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
            print("[hvy] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_GALLERYTEST="1",
                   A2UI_GALLERY_ROWS=str(N),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        if LIGHT:
            env["A2UI_APPEARANCE"] = "light"
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 500 组件渲染余量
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
              "app_content_rendered": ok_app}
    ok = ok_proto and ok_app and alive
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks,
              "detail": {"n_patches": proto.get("n_patches", 0),
                         "tree_nodes": proto.get("tree_nodes", 0),
                         "apply_p95_ms": proto.get("apply_p95_ms"),
                         "tone_px": appd.get("tone_px", 0),
                         "bg_med": appd.get("bg_med"),
                         "dark_px": appd.get("dark_px", 0)}}
    prefix = "gallery_light_" if LIGHT else "gallery_heavy_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[hvy] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"nodes={proto.get('tree_nodes')} apply p95={proto.get('apply_p95_ms')}ms "
          f"tone_px={appd.get('tone_px', 0)}"
          + (f" bg_med={appd.get('bg_med')} dark_px={appd.get('dark_px', 0)}"
             if LIGHT else ""))
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
