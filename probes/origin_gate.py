"""WS 握手 Origin 信任边界门（M53）：防跨站 WebSocket 劫持（CSWSH）。

背景：host 只监听 localhost（铁律），但浏览器里的恶意页面可以直连
ws://localhost:PORT/a2ui 开锅/交互（WebSocket 不受同源策略约束，
CSRF token 也没有）。防御：握手层校验 Origin——无 Origin（原生 App
URLSessionWebSocketTask / 探针客户端不发）与本机页面 Origin 放行，
其余 403 拒绝。

判据：
  1. no_origin_allowed：无 Origin（App 形状）握手成功 + 开锅
     frame.initial 到达；
  2. localhost_origin_allowed：http://localhost:3000 放行 + 开锅正常；
  3. loopback_ip_origin_allowed：http://127.0.0.1:5173 放行；
  4. evil_origin_rejected：http://evil.example.com 握手 403；
  5. https_evil_rejected：https://attacker.test:8443 握手 403；
  6. null_origin_rejected：Origin: null（沙箱 iframe 形状）握手 403；
  7. server_alive_after_rejects：一串被拒后 server 继续正常服务
     （拒绝无状态污染）。

红形状（旧代码）：无校验 → evil Origin 连接成功 → 4/5/6 FAIL。

跑法：.venv/bin/python probes/origin_gate.py
输出：reports/origin_gate_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8949
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 30


def start_host() -> subprocess.Popen:
    log = open("logs/origin_gate_host.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT)),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    raise RuntimeError(f"host on :{HOST_PORT} did not come up")


async def try_connect(origin: str | None, seq: list[int]) -> dict:
    """连一次：返回 {ok, first}——ok=握手成功，first=首帧类型（开锅
    成功应为 frame.initial）。所有连接都开锅（不只测握手，也测业务通）。"""
    import asyncio
    import websockets

    async def one() -> dict:
        seq[0] += 1
        try:
            kw = ({} if origin is None else {"origin": origin})
            async with websockets.connect(URL, open_timeout=10, **kw) as ws:
                await ws.send(json.dumps({
                    "type": "session.open", "session_id": f"og_{seq[0]}",
                    "template": "text_summary", "params": {}}))
                f = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                return {"ok": True, "first": f.get("type")}
        except Exception as e:  # noqa: BLE001 —— 403 形状=InvalidStatus
            return {"ok": False, "status": str(e)[:120]}
    return await one()


async def run_probe() -> dict:
    import asyncio

    results: dict[str, dict] = {}
    seq = [0]
    results["no_origin"] = await try_connect(None, seq)
    results["localhost"] = await try_connect("http://localhost:3000", seq)
    results["loopback"] = await try_connect("http://127.0.0.1:5173", seq)
    results["evil"] = await try_connect("http://evil.example.com", seq)
    results["https_evil"] = await try_connect("https://attacker.test:8443",
                                               seq)
    results["null_origin"] = await try_connect("null", seq)
    # 一串被拒后再来一次正常连接：server 没被坏请求搞挂
    results["after_rejects"] = await try_connect(None, seq)

    checks = {
        "no_origin_allowed": (results["no_origin"]["ok"]
                              and results["no_origin"]["first"]
                              == "frame.initial"),
        "localhost_origin_allowed": (results["localhost"]["ok"]
                                     and results["localhost"]["first"]
                                     == "frame.initial"),
        "loopback_ip_origin_allowed": results["loopback"]["ok"],
        "evil_origin_rejected": (
            not results["evil"]["ok"]
            and "403" in results["evil"]["status"]),
        "https_evil_rejected": (
            not results["https_evil"]["ok"]
            and "403" in results["https_evil"]["status"]),
        "null_origin_rejected": (
            not results["null_origin"]["ok"]
            and "403" in results["null_origin"]["status"]),
        "server_alive_after_rejects": (
            results["after_rejects"]["ok"]
            and results["after_rejects"]["first"] == "frame.initial"),
    }
    return {"checks": checks, "pass": all(checks.values()),
            "detail": {"results": results}}


def main() -> int:
    import asyncio
    if subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}"],
                      capture_output=True, text=True).stdout.strip():
        print(f"[origin] FAIL: 端口 {HOST_PORT} 被占用")
        return 1
    srv = start_host()
    try:
        result = asyncio.run(run_probe())
        for k, v in result["checks"].items():
            print(f"[origin] {k}: {'PASS' if v else 'FAIL'}")
        for name, r in result["detail"]["results"].items():
            print(f"[origin]   {name:<14} ok={r['ok']} "
                  f"{r.get('status', r.get('first', ''))[:60]}")
        out = Path("reports") / (
            f"origin_gate_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[origin] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()


if __name__ == "__main__":
    sys.exit(main())
