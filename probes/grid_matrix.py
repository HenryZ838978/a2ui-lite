"""嵌套矩阵渲染门（M72）：grid in grid。

App 的 gridView 是非 lazy VStack/HStack + ForEach 全量建视图，
child 经 NodeView 递归——嵌套 grid（外层 grid 的 cell 是含
3×3 小 grid 的 column）= 渲染树组合爆炸的真实风险面，从未量化。
gallery（M66-68）是平铺 grid+list，DeepNest（M71）是窄链深，
本门压宽 × 嵌套双轴：n=100 cell → 1101+ 节点、4 层深的组合树。

协议侧：嵌套结构（gm/cell_n/ig_n/ib 徽章）+ 节点数 + 树深 4 +
apply p95 <8ms + seq 连续 + 零 error + st_m 完成态。
App 侧：A2UI_MATRIXTEST=1 开锅渲染，快照哨兵（matrix_full 文件
名——旧二进制无此分支必 FAIL 防假门）+ 徽章 tone 色块像素
（100 cell × 9 徽章首屏真渲染）+ App 存活。

跑法：.venv/bin/python probes/grid_matrix.py
输出：reports/grid_matrix_<ts>.json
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
HOST_PORT = 8970
FAKE_MODEL_PORT = 8897
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_matrix"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 100


def count_nodes(tree: dict) -> int:
    total = 0
    stack = [tree]
    while stack:
        cur = stack.pop()
        total += 1
        stack.extend(cur.get("children", []))
    return total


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

    sid = f"s_mtx_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "grid_matrix",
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
    gm = find_node(tree, "gm")
    ig0 = find_node(tree, "ig_0")
    st = find_node(tree, "st_m")
    checks = {
        "session_open": True,
        "outer_grid_100": gm is not None and len(gm.get("children", [])) == N,
        "nested_grid_present": ig0 is not None and ig0["type"] == "grid",
        "badges_present": find_node(tree, "ib_99_8") is not None,
        "tree_nodes_ge_1000": nodes >= 1000,
        "tree_depth_is_4": tree_depth(tree) == 4,
        "apply_p95_lt_8ms": p95 < 8,
        "st_done": st is not None and st["props"]["state"] == "done",
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks, "n_patches": len(seqs),
                                  "tree_nodes": nodes,
                                  "tree_depth": tree_depth(tree),
                                  "apply_p95_ms": p95}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "matrix_full.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    tone = 0
    for y in range(0, img.size[1], 2):
        for x in range(0, img.size[0], 2):
            r, g, b = p[x, y]
            if b > 55 and b > r + 25 and b > g + 18:      # info 蓝（25% 混合）
                tone += 1
            elif g > 55 and g > r + 20 and g > b + 15:    # ok 绿（25% 混合）
                tone += 1
    # 100 cell × 9 徽章 = 900 徽章；首屏可见部分 tone 色块
    # （M66 口径：n=500 平铺 8827、n=6 786，11 倍区分度）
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
            _fakes.send_openai(self, "嵌套矩阵不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_grid_matrix.log", "w")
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
            print("[mtx] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_MATRIXTEST="1",
                   A2UI_MATRIX_ROWS=str(N),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 1101 节点嵌套渲染余量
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
                         "tree_depth": proto.get("tree_depth"),
                         "apply_p95_ms": proto.get("apply_p95_ms"),
                         "tone_px": appd.get("tone_px", 0)}}
    out = Path("reports") / f"grid_matrix_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[mtx] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"nodes={proto.get('tree_nodes')} depth={proto.get('tree_depth')} "
          f"apply p95={proto.get('apply_p95_ms')}ms tone_px={appd.get('tone_px', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
