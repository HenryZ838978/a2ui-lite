"""断连风暴 resume 门（M25）：高频断连重连下 session 不丢、树不乱。

App 的自动重连（2s 退避 + resume 全量）已有单实例验证；这里压测
协议层最坏情形：3 个 model_qa session 并行，每个被 6 轮
「换连接交接」（断开 → 1s 后全新连接 resume 同 sid）折腾，剧本
不停跑。每轮 resume 都应回放权威树（恰 1 initial）+ 新 patch 续流。

断言（语义口径：M48 起 resume 快照 initial 带当时的权威 seq，不再
归零——归零在 fanout 下会把一直在线的 co-viewer 的帧序号倒退）：
  1. 每 sid 收到的 initial 总数 == 轮数+1（每轮换连接恰回放 1 次）；
  2. 每轮连接内 patch seq 从该轮 initial.seq+1 连续（首轮即从 1 起），
     resume 客户端 lastSeq=initial.seq 从快照点无缝续流；
  3. resume 后树单调：最后一轮 initial 的节点数 >= 第一轮（剧本只加内容）；
  4. 终态完整：最后 initial 权威树 + 其后 patch 构造终树，30 题 OK badge
     全在（断连期间的 patch 帧丢了，但内容在 resume 回放的树里——
     这是 resume 的核心语义，帧丢失 ≠ 内容丢失）；
  5. 0 error 帧；server 全程存活。

跑法：.venv/bin/python probes/reconnect_storm.py
输出：reports/reconnect_storm_<ts>.json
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
FAKE_MODEL_PORT = 8892
HOST_PORT = 8918
N_SIDS = 3
ROUNDS = 6          # 每 sid 换连接次数（第 1 轮 open，之后 5 轮 resume）
N_Q = 30            # 0.35s/题 ≈ 10.5s，覆盖全部交接轮次
Q_PER_S = 0.35


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(Q_PER_S)
        _fakes.send_openai(self, "风暴中的回答。", stream)

    def log_message(self, *a):
        pass


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def count_nodes(t):
    return sum(1 for _ in walk(t))


def badges(frames):
    out = []
    for f in frames:
        if f["type"] != "frame.patch":
            continue
        for op in f["ops"]:
            if op["op"] == "add":
                for n in walk(op["node"]):
                    if n["type"] == "badge":
                        out.append(n["props"].get("text"))
    return out


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/reconnect_storm_server.log", "w")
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
            print("[storm] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        run_tag = time.strftime("%H%M%S")

        async def storm(sid: str) -> dict:
            import websockets
            url = f"ws://localhost:{HOST_PORT}/a2ui"
            rounds: list[list[dict]] = []   # 每轮连接收到的帧
            frames = []
            first_initial_nodes = -1
            last_initial_nodes = -1
            for rnd in range(ROUNDS):
                this_round = []
                rounds.append(this_round)
                async with websockets.connect(url) as ws:
                    msg = {"type": "session.open" if rnd == 0 else "session.resume",
                           "session_id": sid}
                    if rnd == 0:
                        msg["template"] = "model_qa"
                        msg["params"] = {"n": N_Q}
                    await ws.send(json.dumps(msg))
                    # 本轮连接窗口：1.2s 收流，然后整连接扔掉（断连）
                    deadline = asyncio.get_running_loop().time() + 1.2
                    while True:
                        left = deadline - asyncio.get_running_loop().time()
                        if left <= 0:
                            break
                        try:
                            f = json.loads(
                                await asyncio.wait_for(ws.recv(), timeout=left))
                            frames.append(f)
                            this_round.append(f)
                        except (asyncio.TimeoutError, TimeoutError):
                            break
                # 断连后 server 侧感知有延迟，间隔给 sweeper/TTL 逻辑留缝
                await asyncio.sleep(0.8)
            # 最后一轮：剧本可能还没问完，挂一条连接 drain 到底
            tail = []
            rounds.append(tail)
            async with websockets.connect(url) as ws:
                await ws.send(json.dumps({"type": "session.resume",
                                          "session_id": sid}))
                try:
                    while True:
                        f = json.loads(
                            await asyncio.wait_for(ws.recv(), timeout=8))
                        frames.append(f)
                        tail.append(f)
                except (asyncio.TimeoutError, TimeoutError):
                    pass
            inits = [f for f in frames if f["type"] == "frame.initial"]
            if inits:
                first_initial_nodes = count_nodes(inits[0]["root"])
                last_initial_nodes = count_nodes(inits[-1]["root"])
            # 终态树：最后 initial 的权威树 + 其后同连接收到的 patch 顺序 apply
            import copy
            final_tree = copy.deepcopy(inits[-1]["root"]) if inits else None
            if final_tree is not None:
                sys.path.insert(0, str(ROOT))
                from proto.a2ui import apply_patch, sanitize_patch
                for f in tail:
                    if f["type"] == "frame.patch":
                        apply_patch(final_tree, sanitize_patch(f["ops"]),
                                    copy_tree=False)
            return {"frames": frames, "rounds": rounds, "tail": tail,
                    "final_tree": final_tree,
                    "first_initial_nodes": first_initial_nodes,
                    "last_initial_nodes": last_initial_nodes}

        async def run() -> list[dict]:
            sids = [f"rs{run_tag}_{i}" for i in range(N_SIDS)]
            return await asyncio.gather(*(storm(s) for s in sids))

        results = asyncio.run(run())

        # 每轮连接内 seq：快照 initial 带当时的权威 seq（M48：resume 不
        # 再归零——归零会让 fanout 下一直在线的 co-viewer 看到回卷重放），
        # 本轮 patch 从 initial.seq+1 连续；首轮 initial.seq=0 即从 1 起
        def seq_ok(r) -> bool:
            for rnd_frames in r["rounds"]:
                init_seq = next(
                    (f["seq"] for f in rnd_frames
                     if f["type"] == "frame.initial"), None)
                if init_seq is None:
                    continue          # 本轮连接没活到握手（断连竞态）
                sq = [f["seq"] for f in rnd_frames
                      if f["type"] == "frame.patch"]
                if sq != list(range(init_seq + 1,
                                    init_seq + 1 + len(sq))):
                    return False
            return True

        def final_badges(r) -> list:
            if r["final_tree"] is None:
                return []
            return [n["props"].get("text") for n in walk(r["final_tree"])
                    if n["type"] == "badge"]

        checks = {
            "one_initial_per_handoff": all(
                len([f for f in r["frames"]
                     if f["type"] == "frame.initial"]) == ROUNDS + 1
                for r in results),
            "seq_contiguous_from_snapshot": all(seq_ok(r) for r in results),
            "tree_monotonic": all(r["last_initial_nodes"]
                                  >= r["first_initial_nodes"] > 0
                                  for r in results),
            "all_answers_in_final_tree": all(
                final_badges(r).count("OK") == N_Q for r in results),
            "no_error_frames": not [f for r in results for f in r["frames"]
                                    if f.get("type") == "error"],
        }
        seq_detail = [sum(1 for f in r["frames"]
                         if f["type"] == "frame.patch") for r in results]
        final_ok = [final_badges(r).count("OK") for r in results]

        gate = all(checks.values())
        out = Path("reports") / (
            f"reconnect_storm_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "n_sids": N_SIDS, "rounds": ROUNDS, "n_q": N_Q,
            "per_sid": [{"patches": n,
                         "first_nodes": r["first_initial_nodes"],
                         "last_nodes": r["last_initial_nodes"],
                         "ok_badges_final_tree": o}
                        for n, o, r in zip(seq_detail, final_ok, results)],
            "wall_s": round(ROUNDS * 2.0 + 9, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[storm] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[storm] {N_SIDS} sid × {ROUNDS} 轮交接 × {N_Q} 题: "
              f"patch 帧数 {seq_detail}（断连期间帧丢失但树回放）, "
              f"终态树 OK badge {final_ok}/{N_Q}")
        print(f"[storm] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
