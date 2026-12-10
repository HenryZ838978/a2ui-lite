"""ledger 模板真实模型长时漂移门（M30）：账本数字必须精确随调用增长。

ledger 显示 ModelClient 全局流水（calls/prompt_tokens/completion_tokens/
total/ttft_med/errors）。「漂移」= 长时间真实模型使用下，账本数字与
真实调用的偏差（漏计/多计/归零/错误累积）。本探针在 live host（真
模型 Qwen3-4B）上做受控漂移实验：

  1. 开 ledger session 收 initial（记基线账本）；
  2. 循环 N=8 轮：开 text_summary session（打一次真模型）→ 等剧本
     完成 → close → 点 ledger「刷新账本」→ 收账本 replace 帧；
  3. 每轮断言：
     - calls 精确 +1（本轮恰一次模型调用，不多不少）；
     - prompt/completion/total tokens 单调不减；
     - errors 不增；
  4. 期末：ttft_med 有限且 <5s（本地模型合理范围）；
     总 calls == 基线 + 8。

跑法：.venv/bin/python probes/ledger_drift.py   （需要 live 8900 + 8800）
输出：reports/ledger_drift_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
N_ROUNDS = 8


def parse_ledger_value(tree: dict, key: str) -> int | None:
    """从树里抠 tv_<key> 的数值（"12 次"/"1,234 tok"/"—"）。"""
    stack = [tree]
    while stack:
        n = stack.pop()
        if n.get("id") == f"tv_{key}":
            t = n.get("props", {}).get("text", "")
            m = re.search(r"[\d,]+", t.replace("—", ""))
            if not m:
                return None
            return int(m.group(0).replace(",", ""))
        stack.extend(n.get("children", []))
    return None


async def main_async() -> tuple[dict, bool]:
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    url = "ws://localhost:8900/a2ui"
    tag = time.strftime("%H%M%S")
    ledger_sid = f"ld_{tag}"

    async with websockets.connect(url, max_size=8 << 20) as ws:
        # 1. ledger initial（基线）
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": ledger_sid,
                                  "template": "ledger", "params": {}}))
        frames = []

        async def recv_until(deadline_s: float, sink: list):
            deadline = asyncio.get_running_loop().time() + deadline_s
            while True:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    return
                try:
                    sink.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=left)))
                except (asyncio.TimeoutError, TimeoutError):
                    return

        await recv_until(3, frames)
        inits = [f for f in frames if f["type"] == "frame.initial"
                 and f.get("session_id") == ledger_sid]
        assert inits, "ledger initial 没到"
        ledger_tree = inits[0]["root"]
        ledger_seqs = set()

        def current_ledger() -> dict:
            """apply 尚未消费的 ledger 帧，返回最新账本值。"""
            tree = ledger_tree
            for f in frames:
                if (f["type"] == "frame.patch"
                        and f.get("session_id") == ledger_sid
                        and f["seq"] not in ledger_seqs):
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)
                    ledger_seqs.add(f["seq"])
            return {k: parse_ledger_value(tree, k)
                    for k in ("calls", "prompt_tokens",
                              "completion_tokens", "total_tokens",
                              "errors")}

        base = current_ledger()
        rows = [dict(base, round=0)]
        drift_ok = True
        ttft_ms = None

        for i in range(N_ROUNDS):
            # 2a. text_summary 打一次真模型
            sid = f"ts_{tag}_{i}"
            await ws.send(json.dumps({"type": "session.open",
                                      "session_id": sid,
                                      "template": "text_summary",
                                      "params": {}}))
            t0 = time.perf_counter()
            done = False
            deadline = asyncio.get_running_loop().time() + 120
            while not done:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                try:
                    f = json.loads(await asyncio.wait_for(ws.recv(),
                                                          timeout=left))
                    frames.append(f)
                    if (f["type"] == "frame.patch"
                            and f.get("session_id") == sid):
                        tree2 = None
                        # 找 progress 完成标记
                        for op in f["ops"]:
                            if op["op"] == "replace" and \
                                    op.get("node", {}).get("props", {}).get(
                                        "label") == "完成":
                                done = True
                except (asyncio.TimeoutError, TimeoutError):
                    break
            if not done:
                drift_ok = False
                rows.append({"round": i + 1, "error": "text_summary 未完成"})
                continue
            wall = time.perf_counter() - t0
            # 2b. close text_summary
            await ws.send(json.dumps({"type": "session.close",
                                      "session_id": sid}))
            # 2c. 刷新账本
            await ws.send(json.dumps({"type": "interaction",
                                      "session_id": ledger_sid,
                                      "node_id": "btn_refresh",
                                      "event": "tap"}))
            await recv_until(4, frames)
            cur = current_ledger()
            cur["round"] = i + 1
            cur["summary_wall_s"] = round(wall, 1)
            rows.append(cur)
            # 3. 漂移断言：calls 精确 +1
            if cur["calls"] != base["calls"] + i + 1:
                drift_ok = False
                print(f"[drift] 第 {i+1} 轮 calls {base['calls']}+{i+1} != "
                      f"{cur['calls']} —— 计数漂移!")
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if cur[k] < rows[-2][k]:
                    drift_ok = False
                    print(f"[drift] 第 {i+1} 轮 {k} 回退!")
            if cur["errors"] > base["errors"]:
                drift_ok = False
                print(f"[drift] 第 {i+1} 轮 errors 增长!")

        # 4. ttft 中位数：账本行 tv_ttft_med
        ttft_raw = None
        stack = [ledger_tree]
        while stack:
            n = stack.pop()
            if n.get("id") == "tv_ttft_med":
                ttft_raw = n.get("props", {}).get("text")
            stack.extend(n.get("children", []))
        m = re.search(r"([\d.]+)\s*ms", ttft_raw or "")
        ttft_ms = float(m.group(1)) if m else None

        final = rows[-1]
        total_ok = (final.get("calls") == base["calls"] + N_ROUNDS)
        ttft_ok = ttft_ms is not None and ttft_ms < 5000
        checks = {
            "calls_exact_increment": drift_ok,
            "tokens_monotonic": all(
                rows[i + 1].get("total_tokens", 1 << 30)
                >= rows[i].get("total_tokens", 0)
                for i in range(len(rows) - 1)),
            "final_calls_exact": total_ok,
            "ttft_median_sane": ttft_ok,
            "errors_unchanged": final.get("errors") == base.get("errors"),
        }
        return {"checks": checks, "base": base, "rows": rows,
                "ttft_med_ms": ttft_ms}, all(checks.values())


def main() -> int:
    import subprocess
    r = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[drift] FAIL: live host 8900 没起")
        return 1
    r = subprocess.run(["lsof", "-tiTCP:8800", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[drift] FAIL: 模型 8800 没起")
        return 1

    data, gate = asyncio.run(main_async())
    out = Path("reports") / (
        f"ledger_drift_{time.strftime('%Y%m%d_%H%M%S')}.json")
    out.write_text(json.dumps({**data, "pass": gate},
                              ensure_ascii=False, indent=1))
    for k, v in data["checks"].items():
        print(f"[drift] {k}: {'PASS' if v else 'FAIL'}")
    print(f"[drift] 基线 {data['base']['calls']} calls -> "
          f"期末 {data['rows'][-1].get('calls')} calls "
          f"(+{N_ROUNDS} 轮真模型), ttft_med "
          f"{data['ttft_med_ms']}ms")
    for r in data["rows"]:
        print(f"  round {r.get('round')}: {r}")
    print(f"[drift] -> {'PASS' if gate else 'FAIL'} {out}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
