"""混合压力门（M33）：App 10000 行滚动 + 协议级重并发叠加同一 server。

fps_10000 测的是独享 server 的 App 性能；heavy_concurrency 测的是无 App
的协议并发。真实使用是两者叠加：App 在滚 10000 行列表的同时，别的
客户端在打混合负载。本探针把两者拧在一起：

  - 隔离 host :8926 + 假模型 :8887；
  - App A2UI_PERF 模式 10000 行程序化滚动（连同一 server）；
  - 同时 4 条 WS 连接 × 各 2 session（2000 行目录 + model_qa×3）协议
    负载（heavy_concurrency 同款）；
  - 断言：App fps ≥58、协议 4×2 路由/seq/badge 全对、server RSS
    增长 <80MB、双方都活着。

跑法：.venv/bin/python probes/mixed_stress.py
输出：reports/mixed_stress_<ts>.json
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
FAKE_MODEL_PORT = 8887
HOST_PORT = 8926
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
N_CLIENTS = 4
N_ROWS = 2000
APP_ROWS = 10000
PERF_DIR = f"/tmp/a2ui_mixed_{N_ROWS}"
APP_PERF_DIR = f"/tmp/a2ui_mixed_{APP_ROWS}"


def make_dir(d: str, n: int) -> None:
    os.makedirs(d, exist_ok=True)
    have = len(os.listdir(d))
    for i in range(have, n):
        open(f"{d}/item_{i:05d}.txt", "w").close()


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "混合压力回答。", stream)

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


async def protocol_load() -> list[list[dict]]:
    import websockets
    url = f"ws://localhost:{HOST_PORT}/a2ui"

    async def one(i: int):
        async with websockets.connect(url, max_size=8 << 20) as ws:
            mine = []
            for tag, template, params in [
                    (f"mx{i}d", "dir_inventory", {"path": PERF_DIR}),
                    (f"mx{i}q", "model_qa", {"n": 3})]:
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

    return await asyncio.gather(*(one(i) for i in range(N_CLIENTS)))


def main() -> int:
    make_dir(PERF_DIR, N_ROWS)
    make_dir(APP_PERF_DIR, APP_ROWS)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/mixed_stress_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    fps_out = Path("/tmp/a2ui_mixed_stress_fps.json")   # 别落 reports/（会被看板误解析）
    fps_out.unlink(missing_ok=True)
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mix] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)
        rss0 = rss_mb(srv.pid)

        # App：10000 行 perf 滚动，连同一隔离 server
        env = dict(os.environ, A2UI_PERF="1",
                   A2UI_PERF_PATH=APP_PERF_DIR,
                   A2UI_PERF_ROWS=str(APP_ROWS),
                   A2UI_PERF_OUT=str(fps_out.resolve()),
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)

        # 同时跑协议负载（App 自己也在开 dir_inventory 10000 行）
        t0 = time.perf_counter()
        frames = asyncio.run(protocol_load())
        wall = time.perf_counter() - t0

        # 等 App fps 报告（perf 时间线 ~16s）
        for _ in range(50):
            if fps_out.exists():
                break
            time.sleep(1)
        time.sleep(1)
        fps = json.loads(fps_out.read_text()) if fps_out.exists() else {}
        rss1 = rss_mb(srv.pid)

        # 协议负载分析（heavy_concurrency 同款口径）；M50 后 badge 走
        # 「add 生成中 + replace 终态」——apply_patch 维护真树再数
        # （deepcopy：f["root"] 是帧里的持久对象）
        import copy
        sys.path.insert(0, str(ROOT))
        from proto.a2ui import apply_patch, sanitize_patch

        def rebuild(sfs):
            tree = None
            for f in sfs:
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
        for i, fs in enumerate(frames):
            by_sid: dict[str, list[dict]] = {}
            for f in fs:
                if f.get("session_id"):
                    by_sid.setdefault(f["session_id"], []).append(f)
            expect = {f"mx{i}d", f"mx{i}q"}
            if set(by_sid) != expect:
                own_sids_ok = False
            for sid in expect:
                sfs = by_sid.get(sid, [])
                if len([f for f in sfs if f["type"] == "frame.initial"]) != 1:
                    seq_all_ok = False
                sq = [f["seq"] for f in sfs if f["type"] == "frame.patch"]
                if sq != list(range(1, len(sq) + 1)):
                    seq_all_ok = False
                errors += len([f for f in sfs if f.get("type") == "error"])
                tree = rebuild(sfs)
                if tree is not None:
                    badges_ok += sum(
                        1 for n in walk(tree)
                        if n["type"] == "badge"
                        and n["props"].get("text") == "OK")

        checks = {
            "app_fps_ge_58": fps.get("fps_avg", 0) >= 58,
            "own_sids_routed": own_sids_ok,
            "seq_continuous": seq_all_ok,
            "all_model_qa_completed": badges_ok == N_CLIENTS * 3,
            "no_error_frames": errors == 0,
            "server_rss_bounded": (rss1 - rss0) < 80.0,
            "app_alive": app.poll() is None,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"mixed_stress_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "fps": fps, "badges_ok": badges_ok, "errors": errors,
            "server_rss_mb": {"start": rss0, "end": rss1},
            "wall_s": round(wall, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[mix] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[mix] App {APP_ROWS} 行滚动 fps {fps.get('fps_avg')} + "
              f"{N_CLIENTS} 连接 × 2 session 协议负载: badges "
              f"{badges_ok}/{N_CLIENTS * 3}, server "
              f"{rss0:.0f}->{rss1:.0f}MB, {wall:.1f}s")
        print(f"[mix] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
