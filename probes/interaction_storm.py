"""交互风暴门（M38）：单连接 200 连发交互 + pause 穿透实测。

interaction 是 drain 消息循环里唯一同步执行用户操作的路径
（_safe_emit respect_pause=False 穿透挂起——挂起会把 unpause
一起卡死）。这个路径此前只被单测覆盖（几例）和低频点击，从没
压过风暴。做法（隔离 server :8933，ledger 锅不调模型）：

  1. 开 ledger 锅（initial + 1 patch「账本已就绪」）；
  2. 连发 200 个 interaction（btn_refresh tap）——不等响应纯灌入；
  3. 收满 200 patch：seq 全程连续无 gap（drain 串行处理），
     账本值零漂移（无模型调用，200 次刷新 calls 恒等）；
  4. session.pause → 连发 20 个 tap → 20 patch 必须在窗口内到齐
     （穿透挂起实测：交互不等 unpause）→ session.unpause；
  5. 0 error 帧、server 存活、RSS 有界、吞吐实测。

跑法：.venv/bin/python probes/interaction_storm.py
输出：reports/interaction_storm_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8933
LOG = ROOT / "logs/interaction_storm_server.log"
N_STORM = 200
N_PAUSE = 20


async def phase() -> dict:
    import websockets
    url = f"ws://localhost:{HOST_PORT}/a2ui"
    sid = f"istorm_{time.strftime('%H%M%S')}"
    t0 = time.perf_counter()

    async with websockets.connect(url, max_size=4 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "ledger", "params": {}}))
        # 开锅：initial(seq=0) + patch(seq=1, 账本已就绪)
        seqs, calls_vals = [], []
        while not seqs:
            f = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if f.get("type") == "frame.patch" and f.get("session_id") == sid:
                seqs.append(f["seq"])
                calls_vals.extend(op["node"]["props"].get("text", "")
                                  for op in f["ops"]
                                  if op.get("target") == "tv_calls")
        base_calls = calls_vals[-1] if calls_vals else None

        # 风暴：200 个 tap 连发，不等响应
        for _ in range(N_STORM):
            await ws.send(json.dumps({"type": "interaction",
                                      "session_id": sid,
                                      "node_id": "btn_refresh",
                                      "event": "tap"}))
        storm_sent = time.perf_counter()

        # 收满 200 patch（期间 seq 必须连续）
        want = len(seqs) + N_STORM
        contiguous, errors = True, 0
        deadline = asyncio.get_running_loop().time() + 60
        while len(seqs) < want:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(),
                                                      timeout=left))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f.get("type") == "error":
                errors += 1
                continue
            if f.get("type") == "frame.patch" and f.get("session_id") == sid:
                if f["seq"] != seqs[-1] + 1:
                    contiguous = False
                seqs.append(f["seq"])
                calls_vals.extend(op["node"]["props"].get("text", "")
                                  for op in f["ops"]
                                  if op.get("target") == "tv_calls")
        storm_done = time.perf_counter()
        storm_wall = storm_done - storm_sent

        # pause 穿透：20 个 tap 必须在 unpause 前到齐
        await ws.send(json.dumps({"type": "session.pause",
                                  "session_id": sid}))
        await asyncio.sleep(0.3)
        for _ in range(N_PAUSE):
            await ws.send(json.dumps({"type": "interaction",
                                      "session_id": sid,
                                      "node_id": "btn_refresh",
                                      "event": "tap"}))
        want2 = len(seqs) + N_PAUSE
        pause_patch_deadline = asyncio.get_running_loop().time() + 5
        while len(seqs) < want2:
            left = pause_patch_deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(),
                                                      timeout=left))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f.get("type") == "frame.patch" and f.get("session_id") == sid:
                if f["seq"] != seqs[-1] + 1:
                    contiguous = False
                seqs.append(f["seq"])
        pause_penetrated = len(seqs) >= want2
        # 收尾 unpause（ledger 剧本早结束，不应再有 patch——收 2s 确认静默）
        await ws.send(json.dumps({"type": "session.unpause",
                                  "session_id": sid}))
        try:
            while True:
                f = json.loads(await asyncio.wait_for(ws.recv(), 2))
                if f.get("type") == "frame.patch" and \
                        f.get("session_id") == sid:
                    contiguous = False   # unpause 后凭空多 patch = 剧本错乱
        except (asyncio.TimeoutError, TimeoutError):
            pass

        return {
            "n_patches": len(seqs), "expected": 1 + N_STORM + N_PAUSE,
            "contiguous": contiguous, "errors": errors,
            "base_calls": base_calls,
            "final_calls": calls_vals[-1] if calls_vals else None,
            "calls_stable": len(set(calls_vals)) == 1,
            "storm_wall_s": round(storm_wall, 2),
            "storm_per_int_ms": round(storm_wall / N_STORM * 1000, 1),
            "pause_penetrated": pause_penetrated,
        }


def main() -> int:
    log = open(LOG, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT)),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[istorm] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        r = asyncio.run(phase())
        rss = int(subprocess.run(["ps", "-o", "rss=", "-p", str(srv.pid)],
                                 capture_output=True,
                                 text=True).stdout.strip() or 0) / 1024.0

        checks = {
            "all_patches_arrived": r["n_patches"] == r["expected"],
            "seq_contiguous": r["contiguous"],
            "no_error_frames": r["errors"] == 0,
            "ledger_stable_across_refreshes": r["calls_stable"],
            "pause_penetrated": r["pause_penetrated"],
            "server_alive": srv.poll() is None,
            "server_rss_bounded": rss < 150.0,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"interaction_storm_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "result": r,
            "server_rss_mb": round(rss, 1), "n_storm": N_STORM,
            "n_pause": N_PAUSE,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[istorm] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[istorm] {N_STORM} 连发交互 {r['storm_wall_s']}s "
              f"({r['storm_per_int_ms']}ms/交互), patch {r['n_patches']}/"
              f"{r['expected']}, seq 连续 {r['contiguous']}, "
              f"账本 calls {r['final_calls']!r} 全程不变, "
              f"pause 穿透 {r['pause_penetrated']}, server RSS {rss:.0f}MB")
        print(f"[istorm] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
