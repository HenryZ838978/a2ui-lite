"""重矩阵风暴门（M81）：grid_matrix n=1000 200 连发 + pause 穿透。

M73 是 n=100 + 30 交互、M79 是窄深树（1205 节点）200 连发——
宽重树（n=1000 → ≈12003 节点组合树，M72 的 10 倍）上 200 连发
交互 + pause 窗口交叉从未验：每次应答 patch 应用引发整树
re-render 的风暴轴（App 非 lazy ForEach 全量建视图，12003 节点
树 220 次 re-render）。

协议判据：200 连发收满 200 patch 且 seq 连续；pause 中 20 个 tap
穿透到齐；unpause 后静默（无凭空 patch）；resume 终树 gm 1000
cell、ib_999_8 在、节点 ≥12000、树深 4、btn 计数精确（代码同
剧本推导，不手算——M73 教训）、tg/sel 终值权威回显、零 error。
App 判据：快照哨兵（mstorm_full 文件名——旧二进制无此分支必
FAIL 防假门）+ tone 色块 ≥3000（M72 口径：内容在屏上）+ 存活。

跑法：.venv/bin/python probes/matrix_storm.py
输出：reports/matrix_storm_<ts>.json
"""
from __future__ import annotations

import asyncio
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
HOST_PORT = 8975
FAKE_MODEL_PORT = 8905
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_mstorm"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N = 1000
N_STORM = 200
N_PAUSE = 20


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


def storm_interact(i: int) -> dict:
    """风暴剧本（与 App runMatrixStormTest 同款）：i%3 轮换。"""
    if i % 3 == 0:
        return {"node_id": "btn_bump", "event": "tap"}
    if i % 3 == 1:
        return {"node_id": "tg_run", "event": "toggle", "value": i % 6 == 1}
    return {"node_id": "sel_step", "event": "change",
            "value": ["轻", "中", "重"][i % 9 // 3]}


async def protocol_checks() -> tuple[bool, dict]:
    sid = f"mst_{time.strftime('%H%M%S')}"
    errors = 0
    async with websockets.connect(URL, max_size=32 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "grid_matrix",
                                  "params": {"n": N}}))
        tree = None
        seqs = []
        t0 = time.perf_counter()
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 8.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "error":
                errors += 1
                continue
            if f["type"] == "frame.initial":
                tree = f["root"]
            elif f["type"] == "frame.patch":
                seqs.append(f["seq"])
                apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
        if tree is None:
            return False, {"checks": {"session_open": False},
                           "errors": errors}

        # 风暴：200 连发（不等响应纯灌入）→ 收满 200 patch
        for i in range(N_STORM):
            await ws.send(json.dumps({"type": "interaction",
                                      "session_id": sid,
                                      **storm_interact(i)}))
        sent = time.perf_counter()
        contiguous = True
        want = len(seqs) + N_STORM
        deadline = asyncio.get_running_loop().time() + 90
        while len(seqs) < want:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), left))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "error":
                errors += 1
                continue
            if f["type"] == "frame.patch":
                if f["seq"] != seqs[-1] + 1:
                    contiguous = False
                seqs.append(f["seq"])
        storm_wall = time.perf_counter() - sent

        # pause 穿透：20 个 tap 必须在 unpause 前到齐
        await ws.send(json.dumps({"type": "session.pause",
                                  "session_id": sid}))
        await asyncio.sleep(0.3)
        for _ in range(N_PAUSE):
            await ws.send(json.dumps({"type": "interaction",
                                      "session_id": sid,
                                      "node_id": "btn_bump",
                                      "event": "tap"}))
        want2 = len(seqs) + N_PAUSE
        pause_deadline = asyncio.get_running_loop().time() + 5
        while len(seqs) < want2:
            left = pause_deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), left))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "frame.patch":
                if f["seq"] != seqs[-1] + 1:
                    contiguous = False
                seqs.append(f["seq"])
        pause_penetrated = len(seqs) >= want2

        # unpause 后静默（重矩阵剧本早结束，无凭空 patch）
        await ws.send(json.dumps({"type": "session.unpause",
                                  "session_id": sid}))
        try:
            while True:
                f = json.loads(await asyncio.wait_for(ws.recv(), 2))
                if f["type"] == "frame.patch":
                    contiguous = False
                if f["type"] == "error":
                    errors += 1
        except (asyncio.TimeoutError, TimeoutError):
            pass

    # 终树：resume 拉权威树验终态（220 次 re-render 后结构不死）
    async with websockets.connect(URL, max_size=32 << 20) as ws:
        await ws.send(json.dumps({"type": "session.resume",
                                  "session_id": sid}))
        final = None
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 8.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "frame.initial":
                final = f["root"]

    # 期望值：与剧本同公式代码推导（M73 教训——不手算）
    exp_taps = sum(1 for i in range(N_STORM) if i % 3 == 0) + N_PAUSE
    tg_is = [i for i in range(N_STORM) if i % 3 == 1]
    sel_is = [i for i in range(N_STORM) if i % 3 == 2]
    exp_tg = bool(tg_is[-1] % 6 == 1)
    exp_sel = ["轻", "中", "重"][sel_is[-1] % 9 // 3]

    st = find_node(final, "st_m") if final else None
    tg = find_node(final, "tg_run") if final else None
    sel = find_node(final, "sel_step") if final else None
    gm = find_node(final, "gm") if final else None
    checks = {
        "session_open": True,
        "storm_patches_arrived": len(seqs) == want + N_PAUSE,
        "pause_penetrated": pause_penetrated,
        "seq_contiguous": contiguous,
        "zero_error": errors == 0,
        "tree_depth_is_4": final is not None and tree_depth(final) == 4,
        "gm_1000_cells": gm is not None and len(gm.get("children", [])) == N,
        "badge_ib_999_8": find_node(final, "ib_999_8") is not None,
        "tree_ge_12000": final is not None and count_nodes(final) >= 12000,
        "taps_counted": st is not None
        and f"交互 {exp_taps} 次" in st["props"]["text"],
        "ctl_values_echoed": tg is not None and sel is not None
        and tg["props"]["value"] is exp_tg
        and sel["props"]["value"] == exp_sel,
    }
    detail = {"n_patches": len(seqs), "exp_taps": exp_taps,
              "storm_wall_s": round(storm_wall, 2),
              "storm_per_int_ms": round(storm_wall / N_STORM * 1000, 1),
              "tree_nodes": count_nodes(final) if final else 0,
              "tree_depth": tree_depth(final) if final else 0}
    return all(checks.values()), {"checks": checks, "detail": detail}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "mstorm_full.png"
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
            _fakes.send_openai(self, "重矩阵风暴不调模型。",
                               _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_matrix_storm.log", "w")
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
            print("[mst] FAIL: 隔离 server 没起来")
            return 1

        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_MSTORM="1",
                   A2UI_MATRIX_ROWS=str(N),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(48)     # 12003 节点渲染 + 200 交互 + 快照余量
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
              "detail": {**proto.get("detail", {}),
                         "tone_px": appd.get("tone_px", 0)}}
    out = Path("reports") / f"matrix_storm_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[mst] {k:<26} {'PASS' if v else 'FAIL'}")
    d = proto.get("detail", {})
    print(f"storm {N_STORM} 连发 {d.get('storm_wall_s')}s "
          f"({d.get('storm_per_int_ms')}ms/交互), taps {d.get('exp_taps')}, "
          f"nodes {d.get('tree_nodes')}, tone_px={appd.get('tone_px', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
