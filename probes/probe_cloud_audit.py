"""云审计门探针（GOAL 验收表「会话期间非 localhost 出网连接 = 0」）。

静态 + 动态两层：
  静态：server / modelclient 代码里的端点必须全是 localhost/127.0.0.1；
  动态：跑一轮模型会话（text_summary），期间 lsof 抓 host server 与模型
        server 进程的全部 TCP 连接，非 127.0.0.1 即失败。
产出：reports/probe_cloud_audit_<ts>.json
跑法：.venv/bin/python probes/probe_cloud_audit.py
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import websockets


def pids_of(pattern: str) -> list[str]:
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True,
                         text=True).stdout.split()
    return [p for p in out if p]


def conns_of(pid: str) -> list[str]:
    out = subprocess.run(["lsof", "-nP", "-iTCP", "-a", "-p", pid],
                         capture_output=True, text=True).stdout
    peers = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        for p in parts:
            if "->" in p or (p.count(".") >= 3 and ":" in p):
                # NAME 形如 127.0.0.1:8900->127.0.0.1:49637（或 *:8900）
                for end in p.split("->"):
                    peer = end.rsplit(":", 1)[0]
                    if peer not in ("127.0.0.1", "localhost", "*", ""):
                        peers.append(f"{line.split()[0]}:{p}")
    return peers


async def exercise_model() -> None:
    """开一个模型会话，确保期间真的有模型流量。"""
    async with websockets.connect("ws://localhost:8900/a2ui") as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": f"ca_1_{time.strftime('%H%M%S')}",
                                  "template": "text_summary", "params": {}}))
        try:
            while True:
                await asyncio.wait_for(ws.recv(), timeout=30)
        except (asyncio.TimeoutError, TimeoutError):
            pass


def main() -> int:
    # 静态：代码里的端点断言
    src = (Path("server/modelclient.py").read_text()
           + Path("app/Sources/A2UIClient.swift").read_text())
    bad_static = []
    for needle in ("api.openai.com", "anthropic.com", "api.", "https://"):
        if needle in src.replace("https://localhost", ""):
            bad_static.append(needle)

    # 动态：会话期间连接快照
    server_pids = pids_of("python -m server")
    model_pids = pids_of("mlx_lm.server")
    assert server_pids and model_pids, "server/model 进程没在跑"

    async def snapshot_during():
        task = asyncio.create_task(exercise_model())
        await asyncio.sleep(3)   # 模型正在生成中抓快照
        bad = []
        for pid in server_pids + model_pids:
            bad += conns_of(pid)
        await task
        return bad

    bad_dynamic = asyncio.run(snapshot_during())
    report = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "static_bad_patterns": bad_static,
        "server_pids": server_pids,
        "model_pids": model_pids,
        "dynamic_non_localhost": bad_dynamic,
        "GATE_CLOUD_AUDIT_PASS": not bad_static and not bad_dynamic,
    }
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/probe_cloud_audit_"
               f"{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[probe_cloud_audit] "
          f"{'PASS' if report['GATE_CLOUD_AUDIT_PASS'] else 'FAIL'} -> {out}")
    return 0 if report["GATE_CLOUD_AUDIT_PASS"] else 1


if __name__ == "__main__":
    sys.exit(main())
