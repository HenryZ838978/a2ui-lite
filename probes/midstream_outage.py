"""流式中途模型挂掉门（M18）：model_qa 跑到一半模型端点开始 500——
前几题的内容保留、挂掉的题 ERR badge、后续题继续问、seq 连续、0 error 帧。

编排（全 localhost，铁律不破）：
  1. 内嵌假模型（:8898）：前 2 次 chat 返回 200 正常文本，第 3 次起 500。
  2. 隔离 host server（:8912，A2UI_MODEL_URL 指向假模型）。
  3. 开 model_qa n=5，收完帧断言树形态。

跑法：.venv/bin/python probes/midstream_outage.py
输出：reports/midstream_outage_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import _fakes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8912
FAKE_MODEL_PORT = 8898
FAKE_ANSWER = "假模型的第 {} 句话。"
N_QUESTIONS = 5
N_OK_BEFORE_DEATH = 2


class FakeFlakyModel(BaseHTTPRequestHandler):
    """前 N 次 200，之后 500（流式中途挂掉的仿真）。"""

    calls = 0
    lock = threading.Lock()

    def do_POST(self):
        stream = _fakes.wants_stream(self)
        with self.lock:
            FakeFlakyModel.calls += 1
            n = FakeFlakyModel.calls
        if n <= N_OK_BEFORE_DEATH:
            _fakes.send_openai(self, FAKE_ANSWER.format(n), stream)
        else:
            self.send_response(500)
            self.end_headers()

    def log_message(self, *a):   # 安静
        pass


async def collect_frames() -> list[dict]:
    import websockets
    async with websockets.connect(f"ws://localhost:{PORT}/a2ui") as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": "mid1",
                                  "template": "model_qa",
                                  "params": {"n": N_QUESTIONS}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=4)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    return frames


def main() -> int:
    fake = HTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeFlakyModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/midstream_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[midstream] FAIL: 演练 server 没起来")
            return 1
        time.sleep(1)

        frames = asyncio.run(collect_frames())

        inits = [f for f in frames if f["type"] == "frame.initial"]
        patches = [f for f in frames if f["type"] == "frame.patch"]
        errors = [f for f in frames if f["type"] == "error"]
        seqs = [p["seq"] for p in patches]

        # 权威树收不到（WS 是连接视角），从 initial + 逐 patch 重建。
        # M50 后 badge 走「add 生成中 + replace 终态」——只收集 add 节点
        # 会全读到「生成中」，必须 apply_patch 维护真树
        sys.path.insert(0, str(ROOT))
        from proto.a2ui import apply_patch, sanitize_patch

        def walk(n):
            yield n
            for c in n.get("children", []):
                yield from walk(c)

        tree = inits[0]["root"]
        for p in patches:
            apply_patch(tree, sanitize_patch(p["ops"]), copy_tree=False)
        nodes = list(walk(tree))
        badges = [n["props"] for n in nodes if n["type"] == "badge"]
        ok = [b for b in badges if b.get("text") == "OK"]
        err = [b for b in badges if b.get("text") == "ERR"]
        # 前两题的答案文本真的进了树（不是只剩 ERR）
        texts = [n["props"].get("text", "")
                 for n in nodes if n["type"] == "text"]

        checks = {
            "single_initial": len(inits) == 1,
            "all_answered": len(badges) == N_QUESTIONS,
            "first_answers_kept": (len(ok) == N_OK_BEFORE_DEATH
                                  and all(FAKE_ANSWER.format(i) in texts
                                          for i in range(1, N_OK_BEFORE_DEATH + 1))),
            "died_questions_errored": len(err) == N_QUESTIONS - N_OK_BEFORE_DEATH,
            "seq_continuous": seqs == list(range(1, len(seqs) + 1)),
            "no_error_frames": len(errors) == 0,
            "fake_model_called_all": FakeFlakyModel.calls >= N_QUESTIONS,
        }
        gate = all(checks.values())
        out = Path("reports") / f"midstream_outage_{time.strftime('%Y%m%d_%H%M%S')}.json"
        out.write_text(json.dumps({"checks": checks, "pass": gate,
                                   "badges": len(badges), "seqs": seqs},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[midstream] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[midstream] OK={len(ok)} ERR={len(err)} 假模型被调 "
              f"{FakeFlakyModel.calls} 次")
        print(f"[midstream] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
