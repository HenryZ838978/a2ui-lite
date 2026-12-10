"""双 App 混合压力门（M41）：两个重滚动 App + 协议负载挤同一 server。

M33 测了单 App 10000 行滚动 + 4×2 协议负载；M23/M32 测过双 App 但
都是轻自测（autotest/soak）。真实重负载叠加是：两个 App 同时滚
重列表（10000 行 + 5000 行，server 同时分批两棵树、App 端共享
同一台机器的渲染/GPU），外面再挂 2×2 协议混合负载：

  - 隔离 host :8939 + 假模型 :8884；
  - App A：A2UI_PERF 10000 行滚动；App B：A2UI_PERF 5000 行滚动
    （同机双实例，fps 输出各写 /tmp，互不覆盖）；
  - 同时 2 条 WS 连接 × 各 2 session（2000 行目录 + model_qa×3）
    协议负载；
  - 断言：两个 App fps 各 ≥58、协议路由/seq/badge 全对、
    server RSS 增长 <80MB、三方都活着。

跑法：.venv/bin/python probes/dual_app_stress.py
输出：reports/dual_app_stress_<ts>.json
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
FAKE_MODEL_PORT = 8884
HOST_PORT = 8939
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
N_CLIENTS = 2
N_ROWS = 2000
ROWS_A, ROWS_B = 10000, 5000
PROT_DIR = f"/tmp/a2ui_m41_{N_ROWS}"
DIR_A = f"/tmp/a2ui_m41_a_{ROWS_A}"
DIR_B = f"/tmp/a2ui_m41_b_{ROWS_B}"
FPS_A = Path("/tmp/a2ui_m41_fps_a.json")
FPS_B = Path("/tmp/a2ui_m41_fps_b.json")


def make_dir(d: str, n: int) -> None:
    os.makedirs(d, exist_ok=True)
    have = len(os.listdir(d))
    for i in range(have, n):
        open(f"{d}/item_{i:05d}.txt", "w").close()


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "双 App 压力回答。", stream)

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
                    (f"da{i}d", "dir_inventory", {"path": PROT_DIR}),
                    (f"da{i}q", "model_qa", {"n": 3})]:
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


def spawn_app(perf_dir: str, rows: int, fps_out: Path) -> subprocess.Popen:
    env = dict(os.environ, A2UI_PERF="1",
               A2UI_PERF_PATH=perf_dir,
               A2UI_PERF_ROWS=str(rows),
               A2UI_PERF_OUT=str(fps_out.resolve()),
               A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
    return subprocess.Popen([APP], env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def main() -> int:
    make_dir(PROT_DIR, N_ROWS)
    make_dir(DIR_A, ROWS_A)
    make_dir(DIR_B, ROWS_B)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/dual_app_stress_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    FPS_A.unlink(missing_ok=True)
    FPS_B.unlink(missing_ok=True)
    apps: list[subprocess.Popen] = []
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[da] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)
        rss0 = rss_mb(srv.pid)

        apps.append(spawn_app(DIR_A, ROWS_A, FPS_A))
        apps.append(spawn_app(DIR_B, ROWS_B, FPS_B))

        t0 = time.perf_counter()
        frames = asyncio.run(protocol_load())
        wall = time.perf_counter() - t0

        # 等两个 App 的 fps 报告（perf 时间线 ~16s + 竞争余量）
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and not (
                FPS_A.exists() and FPS_B.exists()):
            time.sleep(1)
        time.sleep(1)
        fps_a = json.loads(FPS_A.read_text()) if FPS_A.exists() else {}
        fps_b = json.loads(FPS_B.read_text()) if FPS_B.exists() else {}
        rss1 = rss_mb(srv.pid)
        rss_apps = [rss_mb(a.pid) for a in apps]

        # M50 后 badge 走「add 生成中 + replace 终态」——apply_patch 维护
        # 真树再数（deepcopy：f["root"] 是帧里的持久对象）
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
            expect = {f"da{i}d", f"da{i}q"}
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
            "fps_a_ge_58": fps_a.get("fps_avg", 0) >= 58,
            "fps_b_ge_58": fps_b.get("fps_avg", 0) >= 58,
            "own_sids_routed": own_sids_ok,
            "seq_continuous": seq_all_ok,
            "all_model_qa_completed": badges_ok == N_CLIENTS * 3,
            "no_error_frames": errors == 0,
            "server_rss_bounded": (rss1 - rss0) < 80.0,
            "apps_alive": all(a.poll() is None for a in apps),
            # 固有内存而非泄漏门：10000 行树（30004 节点）+ SwiftUI 渲染
            # 层 ~2.5GB（fps 仍 60）——只防失控，不卡绝对值
            "app_rss_sane": all(r < 3000.0 for r in rss_apps),
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"dual_app_stress_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "fps_a": fps_a.get("fps_avg"), "fps_b": fps_b.get("fps_avg"),
            "rows": {"a": ROWS_A, "b": ROWS_B},
            "badges_ok": badges_ok, "errors": errors,
            "server_rss_mb": {"start": rss0, "end": rss1},
            "app_rss_mb": [round(r, 1) for r in rss_apps],
            "wall_s": round(wall, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[da] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[da] 双 App({ROWS_A}+{ROWS_B} 行) fps {fps_a.get('fps_avg')}"
              f"/{fps_b.get('fps_avg')} + {N_CLIENTS}×2 协议负载: "
              f"badges {badges_ok}/{N_CLIENTS * 3}, server "
              f"{rss0:.0f}->{rss1:.0f}MB, App RSS "
              f"{rss_apps[0]:.0f}/{rss_apps[1]:.0f}MB, {wall:.1f}s")
        print(f"[da] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        for a in apps:
            if a.poll() is None:
                a.terminate()
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
