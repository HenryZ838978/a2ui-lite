"""浅色 × 深链矩阵渲染门（M92）：matrix_nest n=20 d=29 浅色底渲染。

M59 vislight 验的是默认模板、M78 matrix_light 验的是宽嵌套重矩阵
（grid_matrix 1203 节点）——宽 × 深组合树（1187 节点树深 31）在
浅色底上从未验：M87 的深底白字判据在浅色底上是另一套物理
（浅底深字），需按浅色口径实测校准。

协议侧（隔离 host :8978）：M87 同款 13 判据（gm 20 cell / 链底
容器 / 末 cell 链底徽章 / 树深 31 / 节点 1187 代码同剧本 / apply
p95 <8ms / st done / seq 连续 / 零 error / session_open）。
App 侧：A2UI_NMLIGHT=1 + A2UI_APPEARANCE=light 开锅渲染，快照哨兵
（nm_light 文件名——旧二进制无此分支必 FAIL 防假门）+ 浅色底哨兵
（右缘背景亮度 >200，深色下 ≈18——口径自证）+ 深字浅色口径
（浅底上 text 行真渲染，阈值实测校准）+ App 存活。

跑法：.venv/bin/python probes/nest_matrix_light.py
输出：reports/nest_matrix_light_<ts>.json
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
HOST_PORT = 8978
FAKE_MODEL_PORT = 8899
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_nmlight"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 20    # cell 数
D = 29    # 每 cell 链深（总树深 2 + d = 31）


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

    sid = f"nml_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=16 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "matrix_nest",
                                  "params": {"n": N, "d": D}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=6.0)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    if not inits:
        return False, {"checks": {"session_open": False}}
    tree = inits[0]["root"]
    timings = []
    seqs = []
    gc_was = gc.isenabled()
    gc.disable()
    try:
        for f in (f for f in frames if f["type"] == "frame.patch"):
            ops = sanitize_patch(f["ops"])
            best = None
            for _ in range(3):   # 确定性纯计算：重放 3 遍取 min
                base = copy.deepcopy(tree)
                t0 = time.perf_counter()
                apply_patch(base, ops, copy_tree=False)
                ms = (time.perf_counter() - t0) * 1000
                best = ms if best is None or ms < best else best
            timings.append(best)
            seqs.append(f["seq"])
            apply_patch(tree, ops, copy_tree=False)
    finally:
        if gc_was:
            gc.enable()
    timings.sort()
    p95 = timings[int(len(timings) * 0.95)] if timings else 999
    st = find_node(tree, "st_nm")
    exp_nodes = N * (2 * D + 1) + 7
    checks = {
        "session_open": True,
        "outer_grid_n_cells": find_node(tree, "gm") is not None
        and len(find_node(tree, "gm").get("children", [])) == N,
        "chain_bottom_present": find_node(tree, "nc_0_28") is not None,
        "last_cell_badge": find_node(tree, "nb_19") is not None,
        "tree_depth_is_31": tree_depth(tree) == 31,
        "tree_nodes_match": count_nodes(tree) == exp_nodes,
        "apply_p95_lt_8ms": p95 < 8,
        "st_done": st is not None and st["props"]["state"] == "done",
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "n_patches": len(seqs),
                                  "tree_nodes": count_nodes(tree),
                                  "exp_nodes": exp_nodes,
                                  "tree_depth": tree_depth(tree),
                                  "apply_p95_ms": round(p95, 3)}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "nm_light.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    w, h = img.size
    # 浅色底哨兵（M59/M78 口径）：右缘中段竖条中位亮度 >200——
    # 深色口径下同位置 ≈18，口径自证（防主题没生效的假门）
    edge = sorted(p[w - 3, y][0] for y in range(80, h - 80, 4))
    bg_med = edge[len(edge) // 2]
    # 深字（浅色口径，M92 校准）：浅底上的 text 行真渲染
    dark = 0
    # tone 蓝块（badge info 蓝 25% 原色混浅底，M78 口径）
    tone = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r < 100 and g < 100 and b < 100:
                dark += 1
            elif b > 200 and b > r + 40 and b > g + 15:
                tone += 1
    return (bg_med > 200 and dark >= 150,
            {"snapshot_present": True, "bg_med": bg_med, "dark_px": dark,
             "tone_px": tone})


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", "-tiTCP:{p}".format(p=p), "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "深链矩阵浅色渲染不调模型。",
                               _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_nest_matrix_light.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(
                ["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[nml] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_NMLIGHT="1",
                   A2UI_APPEARANCE="light",
                   A2UI_NM_CELLS=str(N),
                   A2UI_NM_DEPTH=str(D),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 渲染 + 快照余量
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
              "app_content_rendered": ok_app,
              "light_bg_applied": appd.get("bg_med", 0) > 200}
    ok = ok_proto and ok_app and alive
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks,
              "detail": {"n_patches": proto.get("n_patches", 0),
                         "tree_nodes": proto.get("tree_nodes", 0),
                         "exp_nodes": proto.get("exp_nodes", 0),
                         "tree_depth": proto.get("tree_depth"),
                         "apply_p95_ms": proto.get("apply_p95_ms"),
                         "bg_med": appd.get("bg_med", 0),
                         "dark_px": appd.get("dark_px", 0),
                         "tone_px": appd.get("tone_px", 0)}}
    out = Path("reports") / f"nest_matrix_light_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[nml] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"nodes={proto.get('tree_nodes')}/{proto.get('exp_nodes')} "
          f"depth={proto.get('tree_depth')} "
          f"apply p95={proto.get('apply_p95_ms')}ms "
          f"bg_med={appd.get('bg_med', 0)} dark_px={appd.get('dark_px', 0)} "
          f"tone_px={appd.get('tone_px', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
