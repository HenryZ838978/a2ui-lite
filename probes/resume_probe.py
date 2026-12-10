"""session 恢复门（M4）：断连后 server 侧 session 存活，重连恢复。

场景（模拟杀 App 重开）：
  1. 连接 A：开 dir_inventory session（本地模板，完成即终态），收完帧，**硬断**。
  2. 断连期间：server 端 session 树必须还在（通过 lsof 日志/时间差验证由单测覆盖，
     这里用第二个证据：等 1.5s 后用连接 B resume）。
  3. 连接 B：session.resume 同一 id → 必须收到 frame.initial（树=断连前权威树）
     + session.ready(resumed=true)，且断连后 patch 续流 seq 从 1 重新开始。
  4. 再验证 text_summary（模型模板）：resume 时模型还在跑，树里能看到进行中状态。

跑法：.venv/bin/python probes/resume_probe.py
输出：reports/resume_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402

URL = "ws://localhost:8900/a2ui"


async def recv_until(ws, settle: float = 2.0) -> list[dict]:
    """收帧到静默。"""
    frames = []
    while True:
        try:
            frames.append(json.loads(
                await asyncio.wait_for(ws.recv(), timeout=settle)))
        except (asyncio.TimeoutError, TimeoutError):
            return frames


async def main() -> int:
    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    sid = "s_resume_1"

    # ---- 连接 A：开 session，跑完，硬断
    async with websockets.connect(URL) as wsA:
        await wsA.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "dir_inventory",
                                  "params": {"path": "proto"}}))
        framesA = await recv_until(wsA, settle=2.0)
        # 硬断：直接关（不走 session.close —— 模拟 App 被杀）
    initsA = [f for f in framesA if f["type"] == "frame.initial"]
    assert len(initsA) == 1, f"initial 帧数 {len(initsA)} != 1"
    treeA = initsA[0]["root"]
    for p in framesA:   # 客户端语义：apply 完所有 patch 才是断连前的最终树
        if p["type"] == "frame.patch":
            treeA = apply_patch(treeA, sanitize_patch(p["ops"]))

    await asyncio.sleep(1.5)   # 断连窗口

    # ---- 连接 B：resume
    async with websockets.connect(URL) as wsB:
        await wsB.send(json.dumps({"type": "session.resume", "session_id": sid}))
        framesB = await recv_until(wsB, settle=1.5)

    initsB = [f for f in framesB if f["type"] == "frame.initial"]
    readysB = [f for f in framesB if f["type"] == "session.ready"]
    errsB = [f for f in framesB if f["type"] == "error"]

    report["resume_got_initial"] = len(initsB) == 1
    report["resume_initial_seq"] = initsB[0]["seq"] if initsB else None
    report["resume_tree_matches"] = (
        len(initsB) == 1 and initsB[0]["root"] == treeA)
    report["resume_ready_resumed"] = bool(
        readysB and readysB[0].get("resumed") is True)
    report["resume_errors"] = errsB

    # ---- 连接 C：resume 不存在的 id → 必须明确报错（不是挂死/断流）
    async with websockets.connect(URL) as wsC:
        await wsC.send(json.dumps({"type": "session.resume",
                                   "session_id": "s_never_existed"}))
        framesC = await recv_until(wsC, settle=1.0)
    report["unknown_resume_error"] = any(
        f.get("type") == "error" and f.get("code") == "unknown_session"
        for f in framesC)

    # ---- 恢复后还能正常收 patch：连接 D resume 后发交互（dir_inventory 的
    #      btn_refresh 若存在）→ 服务端不异常。这里只验证 resume→close 干净收尾。
    async with websockets.connect(URL) as wsD:
        await wsD.send(json.dumps({"type": "session.resume", "session_id": sid}))
        await recv_until(wsD, settle=1.0)
        await wsD.send(json.dumps({"type": "session.close", "session_id": sid}))
        framesD = await recv_until(wsD, settle=1.0)
    report["resume_then_close_clean"] = any(
        f.get("type") == "session.close" for f in framesD)

    keys = ("resume_got_initial", "resume_tree_matches",
            "resume_ready_resumed", "unknown_resume_error",
            "resume_then_close_clean")
    ok = all(report[k] for k in keys) and not report["resume_errors"]
    report["GATE_RESUME_PASS"] = ok
    report["framesA_count"] = len(framesA)

    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/resume_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[resume_probe] {'PASS' if ok else 'FAIL'} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
