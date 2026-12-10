"""REGISTRY CAP 准入门（M31→M46 演化）：满 cap 后新 open 的行为实测。

M9 加了 REGISTRY_CAP=300 + sweeper 30s 周期（超限按 detach 最早强制
回收）。M46 之前活跃 session 不计入踢除——sweeper 只回收 detach 的，
单连接可以无限开锅，无人值守长跑下 registry 无界增长。M46 加准入门：
满 cap 后新 session.open 拒绝（error server_busy，detail=当前占用数），
sweeper 的超限回收降级为多连接 on_open 并发竞态的兜底（检查与注册
之间隔着可阻塞的握手 send）。

M31 版本（单连接开 310 个全部成功 → 断连 → sweeper 踢 11 个）测的是
「被防护路径」——正是准入门现在要堵的形状，探针随之演化。本版用
A2UI_REGISTRY_CAP=12 小 cap 确定性验证：

  1. 一个连接开 12 个 session（全活跃）→ 12 个 initial、0 error；
  2. 第 13 个 open → error server_busy（不是静默吞、不是断连接）；
  3. 既有 session 不受影响：新连接 resume 照常回放 initial；
  4. 拒绝是背压不是死锁：close 2 口 → 新 open 2 口成功（腾位回填）；
  5. 期末 registry size ≤ 12、server 活。

跑法：.venv/bin/python probes/registry_cap.py
输出：reports/registry_cap_<ts>.json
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
HOST_PORT = 8925
CAP = 12                  # A2UI_REGISTRY_CAP（env 可配，默认 300）
LOG = ROOT / "logs/registry_cap_server.log"


async def open_n(ws, tag: str, count: int) -> None:
    for i in range(count):
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": f"{tag}_{i}",
                                  "template": "dir_inventory",
                                  "params": {"path": "/tmp"}}))


async def recv_until(ws, want: str, sid: str | None = None,
                     timeout: float = 20) -> dict | None:
    """收帧直到出现 want 类型的帧（sid 匹配时再按 sid 过滤）。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            f = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        except (asyncio.TimeoutError, TimeoutError):
            break
        if f.get("type") == want and (sid is None
                                      or f.get("session_id") == sid):
            return f
        if f.get("type") == "error" and sid is not None \
                and f.get("session_id") is None:
            # server_busy/session_exists 不带 session_id——直接返回
            return f
    return None


async def phase() -> dict:
    import websockets
    url = f"ws://localhost:{HOST_PORT}/a2ui"
    tag = time.strftime("%H%M%S")

    # 1. 满载：12 个全开
    initials = 0
    async with websockets.connect(url, max_size=8 << 20) as ws:
        await open_n(ws, f"cap_{tag}", CAP)
        f = None
        while initials < CAP:
            f = await recv_until(ws, "frame.initial", timeout=20)
            if f is None or f.get("type") != "frame.initial":
                break
            if f.get("session_id", "").startswith(f"cap_{tag}"):
                initials += 1

        # 2. 第 13 个：server_busy 拒绝
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": f"over_{tag}",
                                  "template": "dir_inventory",
                                  "params": {"path": "/tmp"}}))
        busy = None
        deadline = asyncio.get_running_loop().time() + 10
        while asyncio.get_running_loop().time() < deadline:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f.get("type") == "error":
                busy = f
                break
            if f.get("type") == "frame.initial" \
                    and f.get("session_id") == f"over_{tag}":
                break    # 红模式：旧 server 不拒绝

        # 3. close 2 口腾位
        for i in range(2):
            await ws.send(json.dumps({"type": "session.close",
                                      "session_id": f"cap_{tag}_{i}"}))

    # 4. 既有锅不受影响：新连接 resume；腾位后新 open 成功；回填满后
    #    再开又 busy（detail=cap）——registry 有界的直接行为证据，
    #    不用等 sweeper 的 30s 周期日志
    async with websockets.connect(url, max_size=8 << 20) as ws2:
        await ws2.send(json.dumps({"type": "session.resume",
                                  "session_id": f"cap_{tag}_5"}))
        resumed = await recv_until(ws2, "frame.initial")
        await open_n(ws2, f"back_{tag}", 2)
        backfill = 0
        for _ in range(2):
            f = await recv_until(ws2, "frame.initial")
            if f and f.get("type") == "frame.initial" \
                    and f.get("session_id", "").startswith(f"back_{tag}"):
                backfill += 1
        await ws2.send(json.dumps({"type": "session.open",
                                   "session_id": f"re_over_{tag}",
                                   "template": "dir_inventory",
                                   "params": {"path": "/tmp"}}))
        rebusy = None
        deadline = asyncio.get_running_loop().time() + 10
        while asyncio.get_running_loop().time() < deadline:
            try:
                f = json.loads(await asyncio.wait_for(ws2.recv(), timeout=5))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f.get("type") == "error":
                rebusy = f
                break
            if f.get("type") == "frame.initial" \
                    and f.get("session_id") == f"re_over_{tag}":
                break

    return {"initials": initials, "busy": busy, "resumed": resumed,
            "backfill": backfill, "rebusy": rebusy}


def main() -> int:
    for p in (HOST_PORT,):
        if subprocess.run(["lsof", f"-tiTCP:{p}"], capture_output=True,
                          text=True).stdout.strip():
            print(f"[cap] FAIL: 端口 {p} 被占用")
            return 1
    log = open(LOG, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_REGISTRY_CAP=str(CAP)),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[cap] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        r = asyncio.run(phase())
        log.flush()
        text = LOG.read_text(errors="replace")
        sizes = [int(m) for m in re.findall(r"registry size=(\d+)", text)]
        final_size = sizes[-1] if sizes else -1
        busy = r["busy"]

        checks = {
            "all_cap_sessions_opened": r["initials"] == CAP,
            "busy_rejected": bool(busy) and busy.get("code") == "server_busy"
                             and busy.get("detail") == str(CAP),
            "existing_session_resumable": bool(r["resumed"]),
            "backfill_after_close": r["backfill"] == 2,
            "registry_bounded": bool(r["rebusy"])
                               and r["rebusy"].get("code") == "server_busy"
                               and r["rebusy"].get("detail") == str(CAP),
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"registry_cap_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "cap": CAP,
            "initials": r["initials"], "busy_error": busy,
            "backfill": r["backfill"], "final_registry_size": final_size,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[cap] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[cap] {r['initials']}/{CAP} initial, 第 13 口 "
              f"{'server_busy(' + str(busy.get('detail')) + ')' if busy else '未被拒'}"
              f", resume {bool(r['resumed'])}, 回填 {r['backfill']}/2, "
              f"回填满后再开 "
              f"{'server_busy(' + str(r['rebusy'].get('detail')) + ')' if r['rebusy'] else '未被拒'}")
        print(f"[cap] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
