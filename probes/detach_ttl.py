"""DETACH TTL 过期回收门（M34）：断连超时的 session 才真死。

M4 加了 detach TTL 600s + sweeper 过期回收（"expired after detach"），
但这条路径从未被真实触发（等 10 分钟太长）。M31 测的是 CAP 强制踢，
这里补正常过期路径——DETACH_TTL 现在可配（A2UI_DETACH_TTL env），
探针用 40s 短 TTL 实测：

  1. 隔离 host（A2UI_DETACH_TTL=40，sweeper 周期 30s）；
  2. 开 session A/B（dir_inventory，本地剧本不碰模型）；
  3. 断连 → 立即 resume A → 成功（TTL 内 resume 合法，
     且刷新 detached_at）；
  4. 断连 A，等 75s（40s TTL + sweeper 周期余量）；
  5. resume A → 必须 unknown_session（过期回收了，不是复活僵尸）；
  6. 日志确认 "expired after detach"（A、B 都过期——B 从未 resume）。

跑法：.venv/bin/python probes/detach_ttl.py
输出：reports/detach_ttl_<ts>.json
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
HOST_PORT = 8927
LOG = ROOT / "logs/detach_ttl_server.log"


async def phase() -> dict:
    import websockets
    url = f"ws://localhost:{HOST_PORT}/a2ui"
    tag = time.strftime("%H%M%S")
    sid_a, sid_b = f"da_{tag}", f"db_{tag}"

    async def open_and_close(sid: str):
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"type": "session.open",
                                      "session_id": sid,
                                      "template": "dir_inventory",
                                      "params": {"path": "/tmp"}}))
            f = json.loads(await asyncio.wait_for(ws.recv(), 5))
            assert f["type"] == "frame.initial", f

    async def try_resume(sid: str) -> str:
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"type": "session.resume",
                                      "session_id": sid}))
            f = json.loads(await asyncio.wait_for(ws.recv(), 5))
            return f.get("type")  # frame.initial | error

    # 1-2. 开 A/B，断连
    await open_and_close(sid_a)
    await open_and_close(sid_b)
    await asyncio.sleep(1)

    # 3. TTL 内 resume A：必须成功（回 initial）
    early = await try_resume(sid_a)
    # A 现在又 detach 了（resume 的连接关了）

    # 4. 等 TTL 过期 + sweeper 跑一轮
    await asyncio.sleep(75)

    # 5. 过期后 resume A：必须 unknown_session
    late_a = await try_resume(sid_a)
    late_b = await try_resume(sid_b)
    return {"early_resume": early, "late_resume_a": late_a,
            "late_resume_b": late_b}


def main() -> int:
    log = open(LOG, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_DETACH_TTL="40"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[ttl] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        r = asyncio.run(phase())
        log.flush()
        text = LOG.read_text()
        expired = len(re.findall(r"expired after detach", text))

        checks = {
            "resume_within_ttl_ok": r["early_resume"] == "frame.initial",
            "expired_resume_rejected":
                r["late_resume_a"] == "error",
            "never_resumed_also_expired":
                r["late_resume_b"] == "error",
            "expiry_logged": expired >= 2,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"detach_ttl_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "resumes": r,
            "expired_logged": expired,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[ttl] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[ttl] TTL 内 resume -> {r['early_resume']}; "
              f"过期后 A -> {r['late_resume_a']}, B(从未 resume) -> "
              f"{r['late_resume_b']}; 日志 expired {expired} 次")
        print(f"[ttl] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
