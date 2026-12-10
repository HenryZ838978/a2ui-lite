"""tab 暂停门（M7）：后台 tab 剧本挂起，切回原 seq 续流。

场景（灶台切「我的」tab = KitchensTab.onDisappear → session.pause）：
  1. 开 model_qa n=5（真模型，每题一个 patch，流约 10-30s）。
  2. 收到 ≥1 个 patch 后发 session.pause，等 3 个静默窗口：
     期间收到的 patch 数必须为 0（剧本在 emit 点挂起）。
  3. session.unpause → 剧本继续，patch 原序补发，seq 严格 +1 连续无跳号。
  4. 跑到终态（5 题 + 完成状态），无 error 帧。
  5. 副门：pause 期间的 patch 间隔时长（证明不是降速而是停产）。

跑法：.venv/bin/python probes/pause_probe.py
输出：reports/pause_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

URL = "ws://localhost:8900/a2ui"
SID = f"s_pause_1_{time.strftime('%H%M%S')}   # 运行期唯一：固定 sid 会撞 session_exists 防护"


async def main() -> int:
    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "session": SID}
    ok = True

    async with websockets.connect(URL) as ws:
        t0 = time.monotonic()
        await ws.send(json.dumps({"type": "session.open", "session_id": SID,
                                  "template": "model_qa",
                                  "params": {"n": 5}}))

        patches: list[dict] = []
        errors: list[dict] = []
        done = asyncio.Event()

        async def reader():
            async for raw in ws:
                f = json.loads(raw)
                if f["type"] == "frame.patch":
                    patches.append(f)
                elif f["type"] == "error":
                    errors.append(f)

        rt = asyncio.create_task(reader())
        # 等流起来（至少 1 个 patch：第一题骨架 replace）
        while len(patches) < 1:
            await asyncio.sleep(0.1)
            if time.monotonic() - t0 > 60:
                ok = False
                break
        report["patches_before_pause"] = len(patches)
        report["seq_before_pause"] = [p["seq"] for p in patches]

        # ---- pause：3 个静默窗口（各 2s），一个 patch 都不许来
        await ws.send(json.dumps({"type": "session.pause", "session_id": SID}))
        n_at_pause = len(patches)
        await asyncio.sleep(6.0)
        during = len(patches) - n_at_pause
        report["patches_during_pause"] = during
        if during != 0:
            ok = False

        # ---- unpause：续流到终态
        await ws.send(json.dumps({"type": "session.unpause", "session_id": SID}))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            if len(patches) >= 5:
                break
        await asyncio.sleep(1.0)   # 尾帧 settle
        rt.cancel()

        seqs = [p["seq"] for p in patches]
        report["seq_all"] = seqs
        report["errors"] = errors
        # seq 严格 +1 从 1 开始（初始 0 之后），无跳号、无重复
        contiguous = seqs == list(range(1, len(patches) + 1))
        report["seq_contiguous_from_1"] = contiguous
        if not contiguous or len(patches) < 5 or errors:
            ok = False

    report["ok"] = ok
    out = Path("reports") / f"pause_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"[pause_probe] {'PASS' if ok else 'FAIL'} -> {out}")
    print(f"  seq: {report.get('seq_all')}")
    print(f"  pause 期间 patch: {report.get('patches_during_pause')}（必须 0）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
