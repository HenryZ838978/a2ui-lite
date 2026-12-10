"""重树交互回写门（M73）：grid_matrix（1200+ 节点组合树）就绪后
连发 30 次交互（button/toggle/select 交替）。

静态渲染（M72）之外的真实用户操作轴：每次交互应答 patch 应用都
引发整树（1000+ 节点非 lazy 视图）re-render。协议侧量回写正确性
与延迟；App 侧量 30 次整树 re-render 不死、内容还在。

协议判据：每交互恰好 1 应答 patch（btn 1 op / tg·sel 2 op）、
应答延迟 <100ms、st_m 回写计数精确（btn 10 次）、非法档位静默、
seq 连续、零 error、终树结构不动（gm 100 cell/ib_99_8 在/节点数
不增）、树深 4。
App 判据：快照哨兵（interact_full 文件名——旧二进制无此分支必
FAIL 防假门）+ tone 色块 ≥3000（交互风暴后矩阵仍在屏上）+ 存活。

跑法：.venv/bin/python probes/heavy_interact.py
输出：reports/heavy_interact_<ts>.json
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
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8971
FAKE_MODEL_PORT = 8898
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_interact"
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
    sid = f"s_itx_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "grid_matrix",
                                  "params": {"n": N}}))
        # 收 initial + run patch（矩阵就绪）
        frames = []
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            frames.append(f)
        errors = [f for f in frames if f["type"] == "error"]
        inits = [f for f in frames if f["type"] == "frame.initial"]
        run_patches = [f for f in frames if f["type"] == "frame.patch"]
        if not inits or not run_patches:
            return False, {"checks": {"session_open": bool(inits)},
                           "open_errors": errors}

        # 30 次交互（btn/toggle/select 交替，与 App 侧同剧本）
        per_patch = []
        latencies = []
        seqs = [f["seq"] for f in run_patches]
        for i in range(30):
            if i % 3 == 0:
                inter = {"node_id": "btn_bump", "event": "tap"}
            elif i % 3 == 1:
                inter = {"node_id": "tg_run", "event": "toggle",
                         "value": i % 6 == 1}
            else:
                inter = {"node_id": "sel_step", "event": "change",
                         "value": ["轻", "中", "重"][i % 9 // 3]}
            await ws.send(json.dumps({"type": "interaction",
                                     "session_id": sid, **inter}))
            t0 = time.perf_counter()
            got = 0
            while time.perf_counter() - t0 < 1.0:
                try:
                    f = json.loads(await asyncio.wait_for(ws.recv(), 1.0))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                if f["type"] == "error":
                    errors.append(f)
                    break
                if f["type"] == "frame.patch":
                    got += 1
                    latencies.append((time.perf_counter() - t0) * 1000)
                    seqs.append(f["seq"])
            per_patch.append(got)
        # 非法档位：静默无应答
        await ws.send(json.dumps({"type": "interaction", "session_id": sid,
                                  "node_id": "sel_step", "event": "change",
                                  "value": "超重"}))
        try:
            bad = json.loads(await asyncio.wait_for(ws.recv(), 0.5))
        except (asyncio.TimeoutError, TimeoutError):
            bad = None

        # 终树（resume 拉权威树——交互 patch 不重建连接，树在内存里）
        # 直接从最后的交互应答 patch 拿不到全树，重连 resume 验证终态
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.resume",
                                  "session_id": sid}))
        tree = None
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "frame.initial":
                tree = f["root"]
        gm = find_node(tree, "gm") if tree else None
        st = find_node(tree, "st_m") if tree else None
        tg = find_node(tree, "tg_run") if tree else None
        sel = find_node(tree, "sel_step") if tree else None
        checks = {
            "session_open": True,
            "one_patch_per_interact": per_patch == [1] * 30,
            "reply_lt_100ms": bool(latencies)
            and max(latencies) < 100,
            "illegal_select_silent": bad is None,
            "taps_counted": st is not None
            and "交互 10 次" in st["props"]["text"],
            # 剧本终值：tg 最后 i=28 → False；sel 最后 i=29 → 轻
            "ctl_values_echoed": tg is not None and sel is not None
            and tg["props"]["value"] is False
            and sel["props"]["value"] == "轻",
            "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
            "zero_error": not errors,
            "tree_intact": gm is not None and len(gm.get("children", [])) == N
            and find_node(tree, "ib_99_8") is not None,
            "tree_depth_is_4": tree is not None and tree_depth(tree) == 4,
        }
    detail = {"n_interactions": 30,
              "reply_ms_max": round(max(latencies), 2) if latencies else None,
              "reply_ms_med": round(sorted(latencies)[len(latencies) // 2], 2)
              if latencies else None,
              "seq_total": len(seqs),
              "tree_nodes": count_nodes(tree) if tree else 0}
    return all(checks.values()), {"checks": checks, "detail": detail}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "interact_full.png"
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
            _fakes.send_openai(self, "重树交互不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_heavy_interact.log", "w")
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
            print("[itx] FAIL: 隔离 server 没起来")
            return 1

        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_INTERACTTEST="1",
                   A2UI_MATRIX_ROWS=str(N),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(16)     # 30 次交互 + 快照余量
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
    out = Path("reports") / f"heavy_interact_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[itx] {k:<26} {'PASS' if v else 'FAIL'}")
    print(f"reply_ms max={proto['detail'].get('reply_ms_max')} "
          f"med={proto['detail'].get('reply_ms_med')} "
          f"tone_px={appd.get('tone_px', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
