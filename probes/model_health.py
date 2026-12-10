"""模型端点后台健康探针门（M52）：主复活后**没有新流量**，探活线程
攒证据自动回切（旧 M51 语义下没有流量就永远停在备用）。

编排（全 localhost 假端点）：
  1. 双假模型端点（同 M51）：主 MAIN / 备 BACKUP，alive 开关；
     主端点另记 GET /v1/models 探活次数、chat POST 计数。
  2. host（A2UI_MODEL_URL="主,备"，A2UI_FAILBACK_AFTER=3，
     A2UI_HEALTH_INTERVAL=0.5）。
  3. 剧情：正常锅（MAIN）→ 主挂（切备 BACKUP）→ 主复活 + **静默 4s
     不开锅**（探活周期 0.5s，攒满 3 份证据回切主）→ 开锅（应 MAIN，
     且回切期间 0 chat 流量、主端点被 GET 探活 ≥2 次、备用 0 被探）。

判据：
  1. primary_serves：第 1 锅 MAIN OK；
  2. failover_on_primary_death：主挂后锅照常完成 BACKUP OK（用户无感）；
  3. silent_probe_fallback：静默期后第一锅 MAIN OK——回切全靠探活；
  4. no_chat_traffic_during_silence：静默期间两个端点的 chat POST 都
     不增（真没发流量）；
  5. probe_hits_main：静默期间主端点 GET ≥ fallback_after-1（探活驱动）；
  6. backup_not_probed：备用端点 GET == 0（active 端点不探）；
  7. seq_contiguous：每锅 seq 从 1 连续；8. no_errors：0 error 帧。

红形状（旧代码）：无探活线程 → 静默期 active 停在备用 → 静默后第一锅
BACKUP → silent_probe_fallback FAIL。

跑法：.venv/bin/python probes/model_health.py
输出：reports/model_health_<ts>.json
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
HOST_PORT = 8948
MAIN_PORT = 8895
BACK_PORT = 8896
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 30          # 单锅等待上限（假端点秒回）
FAILBACK_AFTER = 3
HEALTH_INTERVAL = 0.5
SILENCE_S = 4.0       # 静默期：0 chat 流量，纯探活窗口


def walk(n: dict):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def make_endpoint(tag: str, alive: list[bool], calls: list[str],
                  gets: list[int], port: int):
    """可控假模型端点：chat POST 记 calls、GET /v1/models 记 gets。"""

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            gets[0] += 1
            if not alive[0]:
                self.send_response(500)
                self.end_headers()
                return
            _fakes.send_models(self)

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
    log = open("logs/model_health_host.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=(f"http://localhost:{MAIN_PORT},"
                                 f"http://localhost:{BACK_PORT}"),
                 A2UI_FAILBACK_AFTER=str(FAILBACK_AFTER),
                 A2UI_HEALTH_INTERVAL=str(HEALTH_INTERVAL)),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    raise RuntimeError(f"host on :{HOST_PORT} did not come up")


async def one_pot(ws, sid: str) -> dict:
    """开一锅 model_qa n=1，收到 badge 终态（OK/ERR/已停）即返回。"""
    import asyncio
    import copy
    sys.path.insert(0, str(ROOT))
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


async def run_probe() -> dict:
    import asyncio
    import websockets

    pots: dict[str, dict] = {}
    all_errors: list[dict] = []
    seqs_all: list[list[int]] = []

    async with websockets.connect(URL, max_size=1 << 20) as ws:

        async def pot(sid: str, name: str):
            r = await one_pot(ws, sid)
            seqs_all.append(r["seqs"])
            pots[name] = {"answer": r["answer"], "state": r["state"]}
            all_errors.extend(r["errors"])

        # 1. 起手：主端点服务
        await pot("mh_primary", "primary")
        # 2. 主挂 → 真实流量切备用
        main_alive[0] = False
        await pot("mh_fo", "failover")
        # 3. 主复活 + 静默期：不开锅（0 真实流量），探活攒证据回切
        main_alive[0] = True
        chat_before = len(main_calls) + len(back_calls)
        gets_before = (main_gets[0], back_gets[0])
        await asyncio.sleep(SILENCE_S)
        chat_after = len(main_calls) + len(back_calls)
        gets_after = (main_gets[0], back_gets[0])
        # 4. 静默后第一锅：应已回切主（无流量介入的回切）
        await pot("mh_silent", "silent")

    checks = {
        "primary_serves": (pots["primary"]["state"] == "OK"
                           and "MAIN" in pots["primary"]["answer"]),
        "failover_on_primary_death": (pots["failover"]["state"] == "OK"
                                      and "BACKUP" in
                                      pots["failover"]["answer"]),
        "silent_probe_fallback": (pots["silent"]["state"] == "OK"
                                  and "MAIN" in pots["silent"]["answer"]),
        "no_chat_traffic_during_silence": chat_after == chat_before,
        "probe_hits_main": (gets_after[0] - gets_before[0]
                           >= FAILBACK_AFTER - 1),
        "backup_not_probed": back_gets[0] == 0,
        "seq_contiguous": all(
            s == list(range(1, len(s) + 1)) for s in seqs_all),
        "no_errors": not all_errors,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "pots": pots,
            "n_pots": len(pots),
            "main_calls": len(main_calls),
            "back_calls": len(back_calls),
            "main_probes": main_gets[0],
            "back_probes": back_gets[0],
        },
    }


def main() -> int:
    import asyncio
    global main_alive, back_alive, main_calls, back_calls
    global main_gets, back_gets
    for p in (HOST_PORT, MAIN_PORT, BACK_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[health] FAIL: 端口 {p} 被占用")
            return 1
    main_alive, back_alive = [True], [True]
    main_calls, back_calls = [], []
    main_gets, back_gets = [0], [0]
    main_srv = make_endpoint("MAIN", main_alive, main_calls, main_gets,
                             MAIN_PORT)
    back_srv = make_endpoint("BACKUP", back_alive, back_calls, back_gets,
                             BACK_PORT)
    threading.Thread(target=main_srv.serve_forever, daemon=True).start()
    threading.Thread(target=back_srv.serve_forever, daemon=True).start()

    srv = start_host()
    try:
        result = asyncio.run(run_probe())
        for k, v in result["checks"].items():
            print(f"[health] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[health] {d['n_pots']} 锅: " + ", ".join(
            f"{k}={v['state']}/{v['answer'][:10]}"
            for k, v in d["pots"].items()))
        print(f"[health] 探活 GET: 主 {d['main_probes']} 次 / "
              f"备 {d['back_probes']} 次; chat POST: 主 "
              f"{d['main_calls']} 备 {d['back_calls']}")
        out = Path("reports") / (
            f"model_health_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[health] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()
        main_srv.shutdown()
        back_srv.shutdown()


if __name__ == "__main__":
    sys.exit(main())
