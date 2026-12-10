"""慢/挂死模型门（M19）：TTFT 极长与半途 stall 下的骨架先行 + 超时降级。

两个场景（全 localhost）：
  A 慢模型：假模型睡 5s 才回 200 正常文本。断言 initial 骨架在 session.open
    后 ~1.5s 内到达（铁律 4：服务端不许被模型阻塞——首 token 再慢骨架先行），
    内容 patch 后到、seq 连续、0 error 帧。
  B 挂死模型：假模型收下请求后永远不回（连接挂着 stall）。host 以
    A2UI_MODEL_TIMEOUT=3 起隔离实例。断言每题在超时窗口附近降级为 ERR
    （不是挂 120s 默认超时）、骨架 remove、5 题全部问完、seq 连续、0 error 帧。

跑法：.venv/bin/python probes/slow_model.py
输出：reports/slow_model_<ts>.json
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
FAKE_PORT_A, FAKE_PORT_B = 8896, 8895
HOST_A, HOST_B = 8913, 8914
SLOW_S = 5.0
N_QUESTIONS = 3


class SlowModel(BaseHTTPRequestHandler):
    """场景 A：睡 SLOW_S 秒再回正常答案。"""

    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(SLOW_S)
        _fakes.send_openai(self, "慢模型的迟到回答。", stream)

    def log_message(self, *a):
        pass


class StalledModel(BaseHTTPRequestHandler):
    """场景 B：收下请求体后挂住不回（半途 stall 的极端形式）。"""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        time.sleep(300)   # 永不响应；客户端超时才断

    def log_message(self, *a):
        pass


def start_host(port: int, model_port: int, timeout: float) -> subprocess.Popen:
    log = open(f"logs/slow_model_host_{port}.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(port),
                 A2UI_MODEL_URL=f"http://localhost:{model_port}",
                 A2UI_MODEL_TIMEOUT=str(timeout)),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    raise RuntimeError(f"host on :{port} did not come up")


async def collect(port: int, per_frame_to: float, sid: str) -> tuple[list[dict], float]:
    import websockets
    t0 = time.perf_counter()
    async with websockets.connect(f"ws://localhost:{port}/a2ui") as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "model_qa",
                                  "params": {"n": N_QUESTIONS}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=per_frame_to)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    return frames, t0


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def summarize(frames, t0):
    """返回 (initial 延迟, badges, texts, seqs, error 帧数)。

    M50 后 badge/text 走「add 初始 + replace 终态」——必须 apply_patch
    维护真树再读，只收 add 节点会全读到「生成中」。"""
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    t_init = None
    texts, seqs = [], []
    errors = 0
    tree = None
    for f in frames:
        if f["type"] == "frame.initial":
            t_init = f.get("ts") - t0 if f.get("ts") else None
            tree = f["root"]
        elif f["type"] == "frame.patch":
            seqs.append(f["seq"])
            apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
        elif f["type"] == "error":
            errors += 1
    badges = [n["props"].get("text") for n in walk(tree)
              if n["type"] == "badge"] if tree else []
    for n in walk(tree) if tree else []:
        if n["type"] == "text":
            texts.append(n["props"].get("text", ""))
    # frame 里没有 wall-clock ts——initial 延迟用接收时间另算，见 main
    return badges, texts, seqs, errors


async def scenario_a() -> dict:
    """慢模型：骨架先行 + 迟到内容。"""
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT_A), SlowModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    srv = start_host(HOST_A, FAKE_PORT_A, 120)
    try:
        t0 = time.perf_counter()
        frames = []
        import websockets
        async with websockets.connect(f"ws://localhost:{HOST_A}/a2ui") as ws:
            await ws.send(json.dumps({"type": "session.open", "session_id": "slowA",
                                      "template": "model_qa",
                                      "params": {"n": N_QUESTIONS}}))
            t_open = time.perf_counter()
            # 先单独掐 initial 到达时刻（骨架先行证据）
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            t_initial = time.perf_counter()
            assert first["type"] == "frame.initial", first["type"]
            frames.append(first)
            try:
                while True:
                    frames.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=10)))
            except (asyncio.TimeoutError, TimeoutError):
                pass
        badges, texts, seqs, errors = summarize(frames, 0)
        checks = {
            "skeleton_first": t_initial - t_open < 1.5,   # 铁律 4
            "late_content_arrived": badges.count("OK") == N_QUESTIONS,
            "late_answer_in_tree": any("迟到回答" in t for t in texts),
            "seq_continuous": seqs == list(range(1, len(seqs) + 1)),
            "no_error_frames": errors == 0,
            "single_initial": len([f for f in frames
                                  if f["type"] == "frame.initial"]) == 1,
        }
        return {"checks": checks, "pass": all(checks.values()),
                "initial_latency_s": round(t_initial - t_open, 3),
                "badges": badges, "seqs": seqs,
                "wall_total_s": round(time.perf_counter() - t0, 1)}
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()


async def scenario_b() -> dict:
    """挂死模型 + A2UI_MODEL_TIMEOUT=3：窗口内降级 ERR，不是挂默认 120s。"""
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT_B), StalledModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    srv = start_host(HOST_B, FAKE_PORT_B, 3)
    try:
        t0 = time.perf_counter()
        frames = []
        import websockets
        async with websockets.connect(f"ws://localhost:{HOST_B}/a2ui") as ws:
            await ws.send(json.dumps({"type": "session.open", "session_id": "slowB",
                                      "template": "model_qa",
                                      "params": {"n": N_QUESTIONS}}))
            try:
                while True:
                    frames.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=8)))
            except (asyncio.TimeoutError, TimeoutError):
                pass
        wall = time.perf_counter() - t0
        badges, texts, seqs, errors = summarize(frames, 0)
        # 每题超时 3s：3 题串行 ≈ 9-12s 全部降级完（默认 120s 会是 360s+）
        checks = {
            "degraded_all": badges.count("ERR") == N_QUESTIONS,
            "within_timeout_window": wall < N_QUESTIONS * 3 + 15,
            "skeletons_removed": all(
                any(op["op"] == "remove" and op.get("target") == f"skel_q_{i}"
                    for f in frames if f["type"] == "frame.patch"
                    for op in f["ops"])
                for i in range(N_QUESTIONS)),
            "seq_continuous": seqs == list(range(1, len(seqs) + 1)),
            "no_error_frames": errors == 0,
        }
        return {"checks": checks, "pass": all(checks.values()),
                "wall_s": round(wall, 1), "badges": badges, "seqs": seqs}
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()


def main() -> int:
    a = asyncio.run(scenario_a())
    print(f"[slow] A 慢模型: initial {a['initial_latency_s']}s, "
          f"总时长 {a['wall_total_s']}s, badges={a['badges']}")
    for k, v in a["checks"].items():
        print(f"[slow] A {k}: {'PASS' if v else 'FAIL'}")
    b = asyncio.run(scenario_b())
    print(f"[slow] B 挂死模型(timeout=3): 总时长 {b['wall_s']}s, badges={b['badges']}")
    for k, v in b["checks"].items():
        print(f"[slow] B {k}: {'PASS' if v else 'FAIL'}")
    gate = a["pass"] and b["pass"]
    out = Path("reports") / f"slow_model_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"scenario_a": a, "scenario_b": b, "pass": gate},
                              ensure_ascii=False, indent=1))
    print(f"[slow] -> {'PASS' if gate else 'FAIL'} {out}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
