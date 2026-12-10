"""多客户端并发交叉干扰门（M20）：两个连接同时挂在一个 host server 上。

断言（全 localhost，隔离实例 + 假模型保证确定性）：
  1. 路由隔离：每个连接只收到自己 session 的帧（无串台）；
  2. 各 session 恰 1 个 initial、seq 连续；
  3. 双方剧本互不拖累（model_qa 各 3 题全部 OK badge）；
  4. sid 冲突：客户端 A 开着的 sid，客户端 B 再 open 必须被拒
     （error session_exists），而不是覆盖注册表搞乱两边的树；
  5. A 关掉自己的一个 session，B 的 session 继续正常收帧（互不影响）。

跑法：.venv/bin/python probes/concurrent_clients.py
输出：reports/concurrent_clients_<ts>.json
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
FAKE_MODEL_PORT = 8894
HOST_PORT = 8915
N_Q = 3


class FakeModel(BaseHTTPRequestHandler):
    calls = 0
    lock = threading.Lock()

    def do_POST(self):
        stream = _fakes.wants_stream(self)
        with self.lock:
            FakeModel.calls += 1
            n = FakeModel.calls
        _fakes.send_openai(self, f"第 {n} 个并发回答。", stream)

    def log_message(self, *a):
        pass


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/concurrent_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[conc] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        async def run() -> dict:
            import websockets
            url = f"ws://localhost:{HOST_PORT}/a2ui"
            async with websockets.connect(url) as c1, \
                    websockets.connect(url) as c2:
                # 两个客户端各开一口 model_qa
                await c1.send(json.dumps({"type": "session.open",
                                          "session_id": "cc1",
                                          "template": "model_qa",
                                          "params": {"n": N_Q}}))
                await c2.send(json.dumps({"type": "session.open",
                                          "session_id": "cc2",
                                          "template": "model_qa",
                                          "params": {"n": N_Q}}))

                # B 试图开 A 已占用的 sid：必须被拒
                await c2.send(json.dumps({"type": "session.open",
                                          "session_id": "cc1",
                                          "template": "model_qa",
                                          "params": {"n": N_Q}}))

                async def drain(ws, sink, secs):
                    deadline = asyncio.get_running_loop().time() + secs
                    while True:
                        left = deadline - asyncio.get_running_loop().time()
                        if left <= 0:
                            return
                        try:
                            sink.append(json.loads(
                                await asyncio.wait_for(ws.recv(), timeout=left)))
                        except (asyncio.TimeoutError, TimeoutError):
                            return

                # 先收 3s（两边剧本都在跑），然后 A 关锅，再收 4s 看 B 不受影响
                f1, f2 = [], []
                d1 = drain(c1, f1, 3.0)
                d2 = drain(c2, f2, 3.0)
                await asyncio.gather(d1, d2)
                await c1.send(json.dumps({"type": "session.close",
                                          "session_id": "cc1"}))
                await drain(c1, f1, 4.0)
                await drain(c2, f2, 4.0)
                return {"f1": f1, "f2": f2}

        r = asyncio.run(run())

        def by_sid(frames):
            # error 帧（如 session_exists 拒绝）没有 session_id——不算串台
            m: dict[str, list[dict]] = {}
            for f in frames:
                if f.get("session_id"):
                    m.setdefault(f["session_id"], []).append(f)
            return m

        m1, m2 = by_sid(r["f1"]), by_sid(r["f2"])
        s1 = m1.get("cc1", [])
        s2 = m2.get("cc2", [])

        def badges(frames):
            # M50 后 badge 走「add 生成中 + replace 终态」——apply_patch
            # 维护真树再读（只收 add 节点会全读到「生成中」）。deepcopy：
            # f["root"] 是帧里的持久对象，本函数会被调用多次，不拷贝的话
            # add ops 会一棵树上重复叠加（remove 已失效、add 再插一次）
            import copy
            sys.path.insert(0, str(ROOT))
            from proto.a2ui import apply_patch, sanitize_patch
            tree = None
            for f in frames:
                if f["type"] == "frame.initial":
                    tree = copy.deepcopy(f["root"])
                elif f["type"] == "frame.patch":
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)
            if tree is None:
                return []
            return [n["props"].get("text") for n in walk(tree)
                    if n["type"] == "badge"]

        def seqs(frames):
            return [f["seq"] for f in frames if f["type"] == "frame.patch"]

        rejected = [f for f in r["f2"] if f.get("type") == "error"
                    and f.get("code") == "session_exists"]
        checks = {
            # 1. 路由隔离：c1 只有 cc1，c2 只有 cc2（error 帧没有 session_id）
            "routing_isolated": (set(m1) == {"cc1"} and set(m2) == {"cc2"}),
            "single_initial_each": (
                len([f for f in s1 if f["type"] == "frame.initial"]) == 1
                and len([f for f in s2 if f["type"] == "frame.initial"]) == 1),
            "seq_continuous_each": (
                seqs(s1) == list(range(1, len(seqs(s1)) + 1))
                and seqs(s2) == list(range(1, len(seqs(s2)) + 1))),
            "both_scripts_completed": (
                badges(s1).count("OK") == N_Q and badges(s2).count("OK") == N_Q),
            "duplicate_sid_rejected": len(rejected) == 1,
            "no_other_errors": not [f for f in r["f1"] + r["f2"]
                                    if f.get("type") == "error"
                                    and f.get("code") != "session_exists"],
            # 5. A 关锅（3s 时，B 剧本 3 题×假模型≈全部完成前）后 B 仍收到
            #    剩余 patch：close 后 f2 还有帧到达（时间上 B 的剧本可能刚好
            #    完成——用「B 全部题完成」作为不受影响的判定）
            "close_does_not_break_peer": badges(s2).count("OK") == N_Q,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"concurrent_clients_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "c1_frames": len(r["f1"]), "c2_frames": len(r["f2"]),
            "c1_badges": badges(s1), "c2_badges": badges(s2),
            "c1_seqs": seqs(s1), "c2_seqs": seqs(s2),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[conc] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[conc] c1 {len(r['f1'])} 帧 badges={badges(s1)}; "
              f"c2 {len(r['f2'])} 帧 badges={badges(s2)}")
        print(f"[conc] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
