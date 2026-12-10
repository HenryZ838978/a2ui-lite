"""深链矩阵渲染门（M87）：grid 的 cell 是 d 层深链。

M71 验的是纯深链（deep_nest 32 层窄链）、M72 验的是宽嵌套
（grid_matrix cell 内 3×3 小 grid，树深 4）——宽 grid × 每 cell 深链
的组合从未验：非 lazy ForEach 建 n 个 cell、每个 cell 的 NodeView
递归 d 层，两种渲染爆炸的乘积是渲染树组合风险面的最后盲区。
n=20 cell × d=29 链深（总树深 31，贴 proto MAX_DEPTH=32 上限内）
→ 1187 节点。

M90 特大字号口径：argv[1] 传字号档（0-3）——31 层递归链 × kf()
特大字体在 390×844 视口内的布局与文字可见性（M87 验的是
regular 档）。特大档白字哨兵（white_px 显著多于 regular 基线
1212——字放大白像素增多，防档位没生效的假门）。

协议侧（隔离 host :8976）：gm n cell + 深链锚点在树（nc_0_28 链底
容器 / nb_19 末 cell 链底徽章）+ 树深 31 + 节点数（代码同剧本推导，
不手算）+ apply p95 <8ms + seq 连续 + 零 error + st_nm 完成态。
App 侧：A2UI_NMTEST=1 开锅渲染，快照哨兵（nm_full 文件名——旧二进制
无此分支必 FAIL 防假门）+ 白字 ≥150（深链 text 行真渲染，M71 口径）
+ App 存活。

跑法：.venv/bin/python probes/nest_matrix.py [字号档 0-3]
输出：reports/nest_matrix_<ts>.json（特大档 nest_matrix_xlarge_<ts>.json）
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
HOST_PORT = 8976
FAKE_MODEL_PORT = 8896
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_nestmatrix"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 20    # cell 数
D = 29    # 每 cell 链深（总树深 2 + d = 31）
TS = int(sys.argv[1]) if len(sys.argv) > 1 else None   # M90 字号档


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

    sid = f"nm_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "matrix_nest",
                                  "params": {"n": N, "d": D}}))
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
    st = find_node(tree, "st_nm")
    # 期望节点数代码同剧本推导（M73 教训：不手算）：
    # 每 cell = d 层链容器 + d 行 text + 1 链底 badge；外加 root + gm +
    # it_row（_col 含 3 控件子节点 → 4）+ st_nm
    exp_nodes = N * (2 * D + 1) + 7
    checks = {
        "session_open": True,
        "outer_grid_n_cells": gm is not None
                              and len(gm.get("children", [])) == N,
        "chain_bottom_present": find_node(tree, "nc_0_28") is not None,
        "last_cell_badge": find_node(tree, "nb_19") is not None,
        "tree_depth_is_31": tree_depth(tree) == 31,
        "tree_nodes_match": nodes == exp_nodes,
        "apply_p95_lt_8ms": p95 < 8,
        "st_done": st is not None and st["props"]["state"] == "done",
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks, "n_patches": len(seqs),
                                  "tree_nodes": nodes, "exp_nodes": exp_nodes,
                                  "tree_depth": tree_depth(tree),
                                  "apply_p95_ms": p95}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "nm_full.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    w, h = img.size
    white = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r > 180 and g > 180 and b > 180:   # 深底白字（M71 口径）
                white += 1
    return white >= 150, {"snapshot_present": True, "white_px": white}


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", "-tiTCP:{p}".format(p=p), "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "深链矩阵不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):   # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_nest_matrix.log", "w")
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
            print("[nm] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_NMTEST="1",
                   A2UI_NM_CELLS=str(N),
                   A2UI_NM_DEPTH=str(D),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        if TS is not None:
            env["A2UI_TEXTSIZE"] = str(TS)
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 604 节点宽深组合渲染余量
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
    # M90 特大档哨兵：字放大 → 白像素显著多于 regular 基线 1212
    # （实测特大档 2553，阈值取 1800 留双向余量）
    if TS is not None:
        checks["xlarge_applied"] = appd.get("white_px", 0) >= 1800
    ok = ok_proto and ok_app and alive and all(checks.values())
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "textsize": TS, "checks": checks,
              "detail": {"n_patches": proto.get("n_patches", 0),
                         "tree_nodes": proto.get("tree_nodes", 0),
                         "exp_nodes": proto.get("exp_nodes", 0),
                         "tree_depth": proto.get("tree_depth"),
                         "apply_p95_ms": proto.get("apply_p95_ms"),
                         "white_px": appd.get("white_px", 0)}}
    prefix = "nest_matrix_xlarge_" if TS is not None else "nest_matrix_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[nm] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"nodes={proto.get('tree_nodes')}/{proto.get('exp_nodes')} "
          f"depth={proto.get('tree_depth')} "
          f"apply p95={proto.get('apply_p95_ms')}ms "
          f"white_px={appd.get('white_px', 0)}"
          + (f" (档 {TS})" if TS is not None else ""))
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
