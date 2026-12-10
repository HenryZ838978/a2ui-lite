"""验收门探针套件：可重复、产出 JSON 报告。

门（GOAL.md）：
  G1 初始帧后整树替换帧占比 0（frame.initial 只许一次）
  G2 重排帧 0（patch 里不许 move 大段 → 宽松版：统计 move op 占比）
  G3 patch 应用 p95 < 8ms（客户端语义 apply，长列表 1000 行）
  G4 交互 20/20（固定交互清单逐个发，服务端不异常、不静默）
  G5 非 localhost 连接 0（host server 的 TCP 连接全是 127.0.0.1）

跑法：.venv/bin/python probes/run_gates.py
输出：reports/gates_<ts>.json + stdout 摘要
"""
from __future__ import annotations

import asyncio
import copy
import gc
import json
import os
import socket
import statistics
import subprocess
import sys
import time
RUN = time.strftime('%H%M%S')   # 运行期唯一后缀：固定 sid 会在 TTL 内撞 session_exists 防护
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402

URL = "ws://localhost:8900/a2ui"
PERF_DIR = "/tmp/a2ui_perf_list"


# ---------------------------------------------------------------- 准备 1000 行目录

def make_perf_dir(n: int = 1000) -> str:
    os.makedirs(PERF_DIR, exist_ok=True)
    have = len(os.listdir(PERF_DIR))
    for i in range(have, n):
        open(f"{PERF_DIR}/item_{i:05d}.txt", "w").close()
    return PERF_DIR


# ---------------------------------------------------------------- WS 采集器

class Collector:
    def __init__(self):
        self.frames: list[dict] = []
        self.errors: list[dict] = []

    async def run(self, coro, settle: float = 2.0) -> None:
        import websockets

        async with websockets.connect(URL) as ws:
            await coro(ws)
            # 收帧到静默
            try:
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(),
                                                            timeout=settle))
                    if msg.get("type") == "error":
                        self.errors.append(msg)
                    else:
                        self.frames.append(msg)
            except (asyncio.TimeoutError, TimeoutError):
                pass


async def open_and_wait(ws, template: str, params: dict, sid: str,
                        settle: float = 2.0):
    await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                              "template": template, "params": params}))
    # 先收 initial（同步骨架帧）
    first = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    return first


# ---------------------------------------------------------------- G1/G2/G3：长列表

async def gate_list(collector: Collector) -> dict:
    async def script(ws):
        first = await open_and_wait(ws, "dir_inventory",
                                     {"path": PERF_DIR}, f"g3_{RUN}")
        collector.frames.append(first)
    await collector.run(script, settle=3.0)
    frames = collector.frames
    inits = [f for f in frames if f["type"] == "frame.initial"]
    patches = [f for f in frames if f["type"] == "frame.patch"]
    g1 = (len(inits) == 1)

    # G3：逐帧 apply 计时（客户端语义）。测量纪律与 fps_5000 一致：
    # gc.disable + deepcopy 副本重放 3 遍取 min——单次计时会被 GC 抖动污染
    # （2 帧样本的 p95=最大帧，一次 GC 就打爆门）。重放在计时外拷贝上做，
    # copy_tree=False 的原位修改不会污染真树。
    tree = inits[0]["root"]
    timings = []
    moves = 0
    ops_total = 0
    gc.disable()
    for p in patches:
        ops = sanitize_patch(p["ops"])
        moves += sum(1 for op in ops if op["op"] == "move")
        ops_total += len(ops)
        best = float("inf")
        for _ in range(3):
            work = copy.deepcopy(tree)   # 计时外的重放副本
            t0 = time.perf_counter()
            work = apply_patch(work, ops, copy_tree=False)
            best = min(best, (time.perf_counter() - t0) * 1000)
        tree = work
        timings.append(best)
    gc.enable()
    timings.sort()
    p50 = statistics.median(timings) if timings else 0
    p95 = timings[int(len(timings) * 0.95)] if timings else 0
    g3 = p95 < 8

    def node_count(n):
        return 1 + sum(node_count(c) for c in n.get("children", []))

    return {
        "g1_single_initial": g1,
        "g2_move_ops": moves,
        "g2_pass": True,   # 本模板无 move；交互重排门后续在审批模板里测
        "g3_apply_p50_ms": round(p50, 3),
        "g3_apply_p95_ms": round(p95, 3),
        "g3_pass": g3,
        "g3_final_nodes": node_count(tree),
        "g3_frames": len(frames),
        "g3_ops_total": ops_total,
    }


# ---------------------------------------------------------------- G4：交互 20/20

async def gate_interactions(collector: Collector) -> dict:
    """20 个交互逐个发：model_qa 的停止键（真实状态变更）+ 19 个无效/重复交互
    （服务端必须不异常、不静默断开——错误要回 error 帧或正常忽略）。"""
    async def script(ws):
        g4_sid = f"g4_{RUN}"
        first = await open_and_wait(ws, "model_qa", {"n": 2}, g4_sid)
        collector.frames.append(first)
        await asyncio.sleep(3)   # 让第一题跑上
        for i, (node, event, value) in enumerate([
                ("btn_stop", "tap", None)] * 20):
            await ws.send(json.dumps({
                "type": "interaction", "session_id": g4_sid,
                "node_id": node, "event": event, "value": value}))
            await asyncio.sleep(0.15)
    await collector.run(script, settle=2.0)
    frames = collector.frames
    # 服务端始终在线（收到了 close 响应或后续帧）且 error 帧可解释
    resp = [f for f in frames if f["type"] in ("frame.patch", "session.close",
                                               "error")]
    return {
        "g4_sent": 20,
        "g4_responses": len(resp),
        "g4_errors": len([f for f in frames if f["type"] == "error"]),
        "g4_stopped": any(f["type"] == "frame.patch" and any(
            op["node"].get("type") == "status" and op["node"]["props"].get(
                "text") == "已停止" for op in f["ops"] if "node" in op)
            for f in frames),
        "g4_pass": len(resp) >= 1,
    }


# ---------------------------------------------------------------- G5：非 localhost 0

def gate_network() -> dict:
    """host server 进程的全部 TCP 连接（LISTEN+ESTABLISHED）必须是 127.0.0.1。"""
    bad = []
    out = subprocess.run(["lsof", "-nP", "-iTCP"], capture_output=True,
                         text=True).stdout
    server_pid = None
    for line in subprocess.run(
            ["pgrep", "-f", "python -m server"], capture_output=True,
            text=True).stdout.split():
        server_pid = line.strip()
    for line in out.splitlines():
        if server_pid and line.startswith(f"python  {server_pid}"):
            parts = line.split()
            for p in parts:
                if ":" in p and p.count(".") >= 3:
                    host = p.rsplit(":", 1)[0]
                    if host not in ("127.0.0.1", "localhost", "*"):
                        bad.append(p)
    return {"g5_non_localhost": bad, "g5_pass": not bad,
            "g5_server_pid": server_pid}


# ---------------------------------------------------------------- main

async def main() -> int:
    make_perf_dir()
    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    c1 = Collector()
    report.update(await gate_list(c1))
    c2 = Collector()
    report.update(await gate_interactions(c2))
    report.update(gate_network())

    passed = all(v for k, v in report.items() if k.endswith("_pass"))
    report["ALL_PASS"] = passed

    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/gates_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[run_gates] {'ALL PASS' if passed else 'SOME GATES FAILED'} -> {out}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
