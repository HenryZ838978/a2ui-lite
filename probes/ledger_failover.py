"""模型链路可观测门（M56）：failover/回切/探活计数进 Token 账本——
M51/M52 的切换计数原先只在进程内存里，App 和 ledger 都看不见。

编排（全 localhost 假端点，A2UI_FAILBACK_AFTER=2，探活默认关）：
  1. 双假模型端点（主/备，alive 开关），host 多端点。
  2. 开 ledger 锅读基线：active_endpoint=1/2、failovers=0。
  3. 主挂 → 开 model_qa（切备，答案 BACKUP）→ 刷账本：
     active_endpoint=2/2、failovers>=1。
  4. 主复活 → 开 2 锅 model_qa（备用上攒满 FAILBACK_AFTER 回切试探）
     → 刷账本：active_endpoint 回 1/2、fallbacks>=1。
  5. 全程 probe_ok=0 次（探活未启用时不虚报）。

判据：
  1. ledger_renders：账本锅开锅出值（tv_ 非 "--"、seq 连续）；
  2. baseline_endpoint：基线 active_endpoint=1/2 且 failovers=0 次；
  3. failover_visible：主挂切备后账本 active_endpoint=2/2 且
     failovers 较基线增加（切换对用户可见，不再是黑盒）；
  4. fallback_visible：主复活攒满后账本回 1/2 且 fallbacks>=1；
  5. probe_stat_idle：probe_ok 全程 0 次（未启用探针不虚报）；
  6. seq_contiguous：各锅 seq 从 1 连续；7. no_errors：0 error 帧。

跑法：.venv/bin/python probes/ledger_failover.py
输出：reports/ledger_failover_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _fakes

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8961
MAIN_PORT = 8899
BACK_PORT = 8901
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 25
FAILBACK_AFTER = 2


def walk(n: dict):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def make_endpoint(tag: str, alive: list[bool], calls: list[str], port: int):
    """可控假模型端点：alive[0]=False 统一 500；答案带 tag 标记。"""

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            stream = _fakes.wants_stream(self)
            if not alive[0]:
                self.send_response(500)
                self.end_headers()
                return
            calls.append(tag)
            _fakes.send_openai(self, f"{tag}-{len(calls)}", stream)

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), H)


def start_host() -> subprocess.Popen:
    log = open("logs/ledger_failover_host.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=(f"http://localhost:{MAIN_PORT},"
                                 f"http://localhost:{BACK_PORT}"),
                 A2UI_FAILBACK_AFTER=str(FAILBACK_AFTER)),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    raise RuntimeError(f"host on :{HOST_PORT} did not come up")


async def one_pot(ws, sid: str) -> dict:
    """开一锅 model_qa n=1，收到 badge 终态（OK/ERR）即返回。"""
    import asyncio
    sys.path.insert(0, str(ROOT))
    import copy
    from proto.a2ui import apply_patch, sanitize_patch

    await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                              "template": "model_qa", "params": {"n": 1}}))
    tree, seqs, errors = None, [], []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < TIMEOUT:
        try:
            f = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        except (asyncio.TimeoutError, TimeoutError):
            break
        typ = f.get("type")
        if typ == "frame.initial":
            tree = copy.deepcopy(f["root"])
        elif typ == "frame.patch":
            seqs.append(f["seq"])
            apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
            badge = next((n for n in walk(tree)
                          if n.get("id") == "abadge_0"), None)
            if badge and badge["props"].get("text") in ("OK", "ERR", "已停"):
                break
        elif typ == "error":
            errors.append(f)
    answer, state = "", ""
    if tree is not None:
        atxt = next((n for n in walk(tree) if n.get("id") == "atxt_0"), None)
        answer = (atxt or {}).get("props", {}).get("text", "")
        badge = next((n for n in walk(tree) if n.get("id") == "abadge_0"),
                     None)
        state = (badge or {}).get("props", {}).get("text", "")
    return {"answer": answer, "state": state, "seqs": seqs,
            "errors": errors}


async def read_ledger(ws, seqs_out, errors_out) -> dict:
    """读账本当前值：收一帧含 tv_active_endpoint 的 patch，返回 tv_ 值表。"""
    import asyncio

    t0 = time.perf_counter()
    while time.perf_counter() - t0 < TIMEOUT:
        try:
            f = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        except (asyncio.TimeoutError, TimeoutError):
            break
        typ = f.get("type")
        if typ == "frame.patch":
            seqs_out.append(f["seq"])
            vals = {op["target"]: op["node"]["props"]["text"]
                    for op in f["ops"] if op["target"].startswith("tv_")}
            if "tv_active_endpoint" in vals:
                return vals
        elif typ == "error":
            errors_out.append(f)
    return {}


async def refresh_ledger(ws, seqs_out, errors_out) -> dict:
    """tap 刷新按钮 → 收新一轮账本值（不重开锅，真交互路径）。"""
    await ws.send(json.dumps({"type": "interaction",
                              "session_id": "lf_ledger",
                              "node_id": "btn_refresh", "event": "tap"}))
    return await read_ledger(ws, seqs_out, errors_out)


async def run_probe() -> dict:
    import asyncio
    import websockets

    seqs, errors = [], []
    async with websockets.connect(URL, max_size=1 << 20) as ws:
        # 1. 账本基线（主端点服务）
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": "lf_ledger",
                                  "template": "ledger", "params": {}}))
        vals1 = await read_ledger(ws, seqs, errors)

        # 2. 主挂 → model_qa 切备 → 刷账本
        main_alive[0] = False
        pot_fo = await one_pot(ws, "lf_fo")
        vals2 = await refresh_ledger(ws, seqs, errors)

        # 3. 主复活 → 攒满 FAILBACK_AFTER 锅回切 → 刷账本
        main_alive[0] = True
        pots_rec = []
        for k in range(FAILBACK_AFTER):
            pots_rec.append(await one_pot(ws, f"lf_rec_{k}"))
        vals3 = await refresh_ledger(ws, seqs, errors)

    def fo_count(v):
        try:
            return int(v.get("tv_failovers", "0 次").split()[0])
        except (ValueError, IndexError):
            return -1

    checks = {
        "ledger_renders": bool(vals1) and vals1.get("tv_calls", "--") != "--",
        "baseline_endpoint": (vals1.get("tv_active_endpoint") == "1/2"
                             and vals1.get("tv_failovers") == "0 次"),
        "failover_visible": (
            pot_fo["state"] == "OK" and "BACKUP" in pot_fo["answer"]
            and vals2.get("tv_active_endpoint") == "2/2"
            and fo_count(vals2) >= fo_count(vals1) + 1),
        "fallback_visible": (
            all(p["state"] == "OK" for p in pots_rec)
            and vals3.get("tv_active_endpoint") == "1/2"
            and int(vals3.get("tv_fallbacks", "0 次").split()[0]) >= 1),
        "probe_stat_idle": (vals1.get("tv_probe_ok") == "0 次"
                            and vals2.get("tv_probe_ok") == "0 次"
                            and vals3.get("tv_probe_ok") == "0 次"),
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "no_errors": not errors,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "baseline": vals1, "after_failover": vals2,
            "after_fallback": vals3,
            "failover_pot": {"state": pot_fo["state"],
                             "answer": pot_fo["answer"]},
            "recovery_pots": [{"state": p["state"], "answer": p["answer"]}
                              for p in pots_rec],
            "main_calls": len(main_calls), "back_calls": len(back_calls),
        },
    }


def main() -> int:
    import asyncio
    global main_alive, back_alive, main_calls, back_calls
    for p in (HOST_PORT, MAIN_PORT, BACK_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[lf-gate] FAIL: 端口 {p} 被占用")
            return 1
    main_alive, back_alive = [True], [True]
    main_calls, back_calls = [], []
    main_srv = make_endpoint("MAIN", main_alive, main_calls, MAIN_PORT)
    back_srv = make_endpoint("BACKUP", back_alive, back_calls, BACK_PORT)
    threading.Thread(target=main_srv.serve_forever, daemon=True).start()
    threading.Thread(target=back_srv.serve_forever, daemon=True).start()

    srv = start_host()
    try:
        result = asyncio.run(run_probe())
        for k, v in result["checks"].items():
            print(f"[lf-gate] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[lf-gate] 基线 {d['baseline'].get('tv_active_endpoint')} "
              f"failovers={d['baseline'].get('tv_failovers')} -> "
              f"主挂 {d['after_failover'].get('tv_active_endpoint')} "
              f"failovers={d['after_failover'].get('tv_failovers')} -> "
              f"回切 {d['after_fallback'].get('tv_active_endpoint')} "
              f"fallbacks={d['after_fallback'].get('tv_fallbacks')}")
        out = Path("reports") / (
            f"ledger_failover_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[lf-gate] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()
        main_srv.shutdown()
        back_srv.shutdown()


if __name__ == "__main__":
    sys.exit(main())
