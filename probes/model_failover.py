"""多模型端点故障切换门（M51）：A2UI_MODEL_URL 逗号多端点，主挂自动
切备用、主复活试探回切、全挂降级不断流、复活自愈。

编排（全 localhost 假端点，行为可控可复活）：
  1. 双假模型端点：主（答案 MAIN-<n>）、备（答案 BACKUP-<n>），各带
     alive 开关（挂=统一 500）。
  2. host（A2UI_MODEL_URL="主,备"，A2UI_FAILBACK_AFTER=3）。
  3. 剧本：正常锅（MAIN）→ 主挂（备用接管）→ 主挂期间稳定 → 主复活
     （有限锅内回切 MAIN）→ 主备全挂（ERR 降级不断流）→ 备复活
     （自愈 BACKUP）。

判据：
  1. primary_serves：起手主端点服务（第 1 锅 OK badge + 答案含 MAIN）；
  2. failover_on_primary_death：主挂后新锅照常完成（OK + BACKUP）——
     用户无感，只是换了模型实例；
  3. backup_stable：主挂期间连续两锅都 BACKUP OK（切换是稳态不是碰巧）；
  4. fallback_after_recovery：主复活后 ≤ FAILBACK_AFTER+2 锅内答案回到
     MAIN（回切试探生效，不须等备用也挂）；
  5. both_down_degrades：主备全挂 → 新锅 badge ERR（降级路径）、
     0 error 帧、server 活；
  6. recovery_after_all_down：备用复活后新锅立即 OK BACKUP（客户端无
     状态，下一次调用就成功）；
  7. seq_contiguous：全程 seq 连续；8. no_errors：0 error 帧。

跑法：.venv/bin/python probes/model_failover.py
输出：reports/model_failover_<ts>.json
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
HOST_PORT = 8947
MAIN_PORT = 8893
BACK_PORT = 8894
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 30          # 单锅等待上限（假端点秒回）
FAILBACK_AFTER = 3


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
    log = open("logs/model_failover_host.log", "w")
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
    """开一锅 model_qa n=1，收到 badge 终态（OK/ERR/已停）即返回。"""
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
    answer = ""
    if tree is not None:
        atxt = next((n for n in walk(tree) if n.get("id") == "atxt_0"), None)
        answer = (atxt or {}).get("props", {}).get("text", "")
        badge = next((n for n in walk(tree) if n.get("id") == "abadge_0"),
                     None)
        state = (badge or {}).get("props", {}).get("text", "")
    else:
        state = ""
    return {"answer": answer, "state": state, "seqs": seqs,
            "errors": errors}


async def run_probe() -> dict:
    import asyncio
    import websockets

    all_errors: list[dict] = []
    pots: dict[str, dict] = {}
    pot_results: list[dict] = []

    def record(name, r):
        pots[name] = {"answer": r["answer"], "state": r["state"]}
        pot_results.append(r)
        all_errors.extend(r["errors"])

    async with websockets.connect(URL, max_size=1 << 20) as ws:
        # 1. 起手：主端点服务
        record("primary", await one_pot(ws, "mf_primary"))
        # 2. 主挂 → 切备用
        main_alive[0] = False
        record("failover_1", await one_pot(ws, "mf_fo1"))
        record("failover_2", await one_pot(ws, "mf_fo2"))   # 3. 备用稳态
        # 4. 主复活 → 有限锅内回切（active 在备用上，成功 FAILBACK_AFTER
        #    次后试探回主；主活着就接住）
        main_alive[0] = True
        for k in range(FAILBACK_AFTER + 2):
            record(f"recovery_{k}", await one_pot(ws, f"mf_rec_{k}"))
            if "MAIN" in pots[f"recovery_{k}"]["answer"]:
                break
        # 5. 主备全挂 → ERR 降级不断流
        main_alive[0] = False
        back_alive[0] = False
        record("both_down", await one_pot(ws, "mf_bothdown"))
        # 6. 备复活 → 立即自愈
        back_alive[0] = True
        record("healed", await one_pot(ws, "mf_healed"))

    rec = [pots[f"recovery_{k}"]["answer"] for k in range(FAILBACK_AFTER + 2)
           if f"recovery_{k}" in pots]

    def per_pot_seqs(r):
        # 每锅独立 session：seq 各自从 1 连续
        return r["seqs"] == list(range(1, len(r["seqs"]) + 1))

    checks = {
        "primary_serves": (pots["primary"]["state"] == "OK"
                           and "MAIN" in pots["primary"]["answer"]),
        "failover_on_primary_death": (pots["failover_1"]["state"] == "OK"
                                      and "BACKUP" in
                                      pots["failover_1"]["answer"]),
        "backup_stable": all(
            pots[k]["state"] == "OK" and "BACKUP" in pots[k]["answer"]
            for k in ("failover_1", "failover_2")),
        "fallback_after_recovery": bool(rec) and any("MAIN" in a
                                                      for a in rec),
        "both_down_degrades": pots["both_down"]["state"] == "ERR",
        "recovery_after_all_down": (pots["healed"]["state"] == "OK"
                                    and "BACKUP" in
                                    pots["healed"]["answer"]),
        "seq_contiguous": all(per_pot_seqs(r) for r in pot_results),
        "no_errors": not all_errors,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "pots": pots,
            "n_pots": len(pots),
            "main_calls": len(main_calls),
            "back_calls": len(back_calls),
        },
    }


def main() -> int:
    import asyncio
    global main_alive, back_alive, main_calls, back_calls
    for p in (HOST_PORT, MAIN_PORT, BACK_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[failover] FAIL: 端口 {p} 被占用")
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
            print(f"[failover] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[failover] {d['n_pots']} 锅: " + ", ".join(
            f"{k}={v['state']}/{v['answer'][:10]}"
            for k, v in d["pots"].items()))
        out = Path("reports") / (
            f"model_failover_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[failover] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()
        main_srv.shutdown()
        back_srv.shutdown()


if __name__ == "__main__":
    sys.exit(main())
