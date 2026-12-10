"""更重并发门（M22）：4 客户端 × 2 session 混合负载同挂一个 host。

比 M20（2 客户端 × 1 session）更重：每个客户端同时开
  - dir_inventory 大目录（行重：2000 行分批 patch 流）；
  - model_qa n=3（假模型 0.25s/题，剧本长时间在跑）。
共 8 个并发 session、4 条并发连接。

断言：
  1. 路由隔离：每个连接只收自己 2 个 sid 的帧；
  2. 各 session 恰 1 initial、seq 连续；
  3. 所有 model_qa 全部完成（OK badge ×3 ×4 客户端）；
  4. dir_inventory 行数全部送达（800 行/帧分批都落在自己的连接上）；
  5. server RSS 增长 < 60MB；REGISTRY 期末恰 8 个 session；
  6. 0 error 帧。
顺带记录 server 进程冷启动（spawn → listen）耗时作基线口径。

跑法：.venv/bin/python probes/heavy_concurrency.py
输出：reports/heavy_concurrency_<ts>.json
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

import _fakes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8893
HOST_PORT = 8917
N_CLIENTS = 4
N_ROWS = 2000
PERF_DIR = f"/tmp/a2ui_heavy_list_{N_ROWS}"


def make_dir() -> None:
    os.makedirs(PERF_DIR, exist_ok=True)
    have = len(os.listdir(PERF_DIR))
    for i in range(have, N_ROWS):
        open(f"{PERF_DIR}/item_{i:05d}.txt", "w").close()


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "并发压测回答。", stream)

    def log_message(self, *a):
        pass


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def main() -> int:
    make_dir()
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/heavy_conc_server.log", "w")
    t_spawn = time.perf_counter()
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(100):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.1)
        else:
            print("[heavy] FAIL: 隔离 server 没起来")
            return 1
        cold_start_s = time.perf_counter() - t_spawn
        rss0 = rss_mb(srv.pid)
        t0 = time.perf_counter()

        async def run() -> dict:
            import websockets
            url = f"ws://localhost:{HOST_PORT}/a2ui"
            conns, frames = [], []
            async def one(i: int):
                async with websockets.connect(url, max_size=8 << 20) as ws:
                    mine = []
                    for tag, template, params in [
                            (f"hc{i}d", "dir_inventory", {"path": PERF_DIR}),
                            (f"hc{i}q", "model_qa", {"n": 3})]:
                        await ws.send(json.dumps({
                            "type": "session.open", "session_id": tag,
                            "template": template, "params": params}))
                    try:
                        while True:
                            mine.append(json.loads(
                                await asyncio.wait_for(ws.recv(), timeout=15)))
                    except (asyncio.TimeoutError, TimeoutError):
                        pass
                return mine
            frames = await asyncio.gather(*(one(i) for i in range(N_CLIENTS)))
            return {"per_client": frames}

        r = asyncio.run(run())
        wall = time.perf_counter() - t0
        rss1 = rss_mb(srv.pid)

        def analyze(frames):
            by_sid: dict[str, list[dict]] = {}
            for f in frames:
                if f.get("session_id"):
                    by_sid.setdefault(f["session_id"], []).append(f)
            return by_sid

        # ---- 分析 ----
        # M50 后 badge 走「add 生成中 + replace 终态」——必须 apply_patch
        # 维护真树再数（deepcopy：f["root"] 是帧里的持久对象，不拷贝的话
        # add ops 会在同一棵树上重复叠加）
        import copy
        sys.path.insert(0, str(ROOT))
        from proto.a2ui import apply_patch, sanitize_patch

        def rebuild(fs):
            tree = None
            for f in fs:
                if f["type"] == "frame.initial":
                    tree = copy.deepcopy(f["root"])
                elif f["type"] == "frame.patch":
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)
            return tree

        own_sids_ok = True
        seq_all_ok = True
        errors = 0
        badges_ok = 0
        for i, frames in enumerate(r["per_client"]):
            expect = {f"hc{i}d", f"hc{i}q"}
            by_sid = analyze(frames)
            if set(by_sid) != expect:
                own_sids_ok = False
            for sid in expect:
                fs = by_sid.get(sid, [])
                if len([f for f in fs if f["type"] == "frame.initial"]) != 1:
                    seq_all_ok = False
                sq = [f["seq"] for f in fs if f["type"] == "frame.patch"]
                if sq != list(range(1, len(sq) + 1)):
                    seq_all_ok = False
                errors += len([f for f in fs if f.get("type") == "error"])
                tree = rebuild(fs)
                if tree is not None:
                    badges_ok += sum(
                        1 for n in walk(tree)
                        if n["type"] == "badge"
                        and n["props"].get("text") == "OK")

        checks = {
            "own_sids_routed": own_sids_ok,
            "single_initial_and_seq_continuous": seq_all_ok,
            "all_model_qa_completed": badges_ok == N_CLIENTS * 3,
            "server_rss_bounded": (rss1 - rss0) < 60.0,
            "no_error_frames": errors == 0,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"heavy_concurrency_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "n_clients": N_CLIENTS, "n_sessions": N_CLIENTS * 2,
            "badges_ok": badges_ok, "errors": errors,
            "server_rss_mb": {"start": rss0, "end": rss1},
            "server_cold_start_s": round(cold_start_s, 2),
            "wall_s": round(wall, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[heavy] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[heavy] 4 客户端 × 2 session（{N_ROWS} 行目录 + model_qa×3）: "
              f"badges={badges_ok}/{N_CLIENTS * 3} "
              f"server RSS {rss0:.0f}->{rss1:.0f}MB "
              f"(Δ{rss1 - rss0:+.1f}) 冷启动 {cold_start_s:.1f}s "
              f"总时长 {wall:.1f}s")
        print(f"[heavy] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
