"""model_qa 流式打字机 + 停止键 delta 粒度打断门（M50）。

M49 把 text_summary 改流式后，model_qa 仍是「每题憋完整答案一次性出 +
停止键只在题与题之间生效」：用户盯着「生成中」干等整题生成，停止也要
等当前题答完。M50 把 ModelQA.run 改为 chat_stream 循环：atxt 渐进
replace（打字机）、循环内每个 delta 检查 self._stopped（delta 粒度打断
——不等整题生成完）。

判据（隔离 host + 真模型 :8800，n=3 题）：
  1. first_question_ok：第 1 题完整答完（badge OK）——流式不破坏正常路径；
  2. typewriter_patches：atxt_1 渐进 replace patch ≥2 条（条数而非 ops 数，
     旧代码整题憋完只有终态 1 次 replace）；
  3. partial_answer_before_stop：发出 stop 前第 2 题已有部分答案显示
     （停止打在「正在生成」上，而不是题还没开始）；
  4. stopped_badge：被打断题 badge=已停/tone=info（不是 OK——OK 说明
     等完了整题才发现停止）；
  5. stop_latency_delta：stop 发出到「已停」badge 到达 ≤2s（真模型 delta
     频繁，delta 粒度应亚秒级；旧题级打断要等整题 3-5s+）；
  6. later_questions_not_started：第 3 题骨架还在（打断后剧本终止）；
  7. seq_contiguous：全程 seq 连续；8. no_errors：0 error 帧。

跑法：.venv/bin/python probes/qa_stream_stop.py
输出：reports/qa_stream_stop_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8945
REAL_MODEL_PORT = 8800
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 60          # 3 题真模型 ≤20s；红形状（无渐进）60s 即判


def walk(n: dict):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def find(tree: dict, nid: str) -> dict | None:
    return next((n for n in walk(tree) if n.get("id") == nid), None)


def start_host() -> subprocess.Popen:
    log = open("logs/qa_stream_stop_host.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{REAL_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    raise RuntimeError(f"host on :{HOST_PORT} did not come up")


async def run_probe() -> dict:
    import asyncio
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    t0 = time.perf_counter()
    stop_sent_at = None
    stopped_seen_at = None
    n_atxt1_before_stop = 0        # stop 前第 2 题部分答案 patch 条数
    patches = []                  # (时刻, frame)
    tree = None
    async with websockets.connect(URL, max_size=1 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": "m50",
                                  "template": "model_qa",
                                  "params": {"n": 3}}))
        while True:
            try:
                f = json.loads(await asyncio.wait_for(
                    ws.recv(), timeout=TIMEOUT))
            except TimeoutError:    # 红形状：流式形状永不出现（旧代码憋尾）
                return {"pass": False, "error": "timeout waiting for frames",
                        "detail": {"n_patches": len(patches),
                                   "stop_sent_at": stop_sent_at,
                                   "note": "旧代码无渐进 patch，stop 打点"
                                           "条件（生成中+部分答案）永不满足"}}
            typ = f.get("type")
            if typ == "frame.initial":
                tree = f["root"]
            elif typ == "frame.patch":
                now = time.perf_counter() - t0
                patches.append((now, f))
                if f.get("session_id") != "m50":
                    continue
                apply_patch(tree, sanitize_patch(f["ops"]),
                            copy_tree=False)
                b1 = find(tree, "abadge_1")
                a1 = find(tree, "atxt_1")
                has_partial = a1 is not None \
                    and a1["props"].get("text")
                if stop_sent_at is None:
                    if b1 and b1["props"].get("text") == "生成中" \
                            and has_partial:
                        # 第 2 题正在流式且部分答案已上屏：此刻打停止
                        n_atxt1_before_stop = sum(
                            1 for t, _ in patches if any(
                                op.get("node", {}).get("id") == "atxt_1"
                                and op.get("op") == "replace"
                                for op in _["ops"]))
                        stop_sent_at = now
                        await ws.send(json.dumps(
                            {"type": "interaction", "session_id": "m50",
                             "node_id": "btn_stop", "event": "tap",
                             "value": None}))
                elif stopped_seen_at is None and b1 \
                        and b1["props"].get("text") == "已停":
                    stopped_seen_at = now
                    break           # 终态到达，证据齐了
            elif typ == "error":
                return {"pass": False, "error_frame": f,
                        "detail": {"n_patches": len(patches)}}
            if time.perf_counter() - t0 > TIMEOUT:
                return {"pass": False,
                        "error": "timeout waiting for stop shape",
                        "detail": {"n_patches": len(patches),
                                   "stop_sent_at": stop_sent_at}}

    # 第 2 题全程的 atxt_1 replace patch 条数（打字机证据）
    n_atxt1_total = sum(1 for t, _ in patches if any(
        op.get("node", {}).get("id") == "atxt_1" and op.get("op") == "replace"
        for op in _["ops"]))
    b0 = find(tree, "abadge_0")
    b1 = find(tree, "abadge_1")
    a1 = find(tree, "atxt_1")
    skel2 = find(tree, "skel_q_2")
    seqs = [f["seq"] for _, f in patches]

    checks = {
        "first_question_ok": b0 is not None
                             and b0["props"].get("text") == "OK",
        "typewriter_patches": n_atxt1_total >= 2,
        "partial_answer_before_stop": n_atxt1_before_stop >= 1,
        "stopped_badge": b1 is not None
                         and b1["props"].get("text") == "已停"
                         and b1["props"].get("tone") == "info",
        "stop_latency_delta": stop_sent_at is not None
                              and stopped_seen_at is not None
                              and stopped_seen_at - stop_sent_at <= 2.0,
        "later_questions_not_started": skel2 is not None,
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "no_errors": True,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "n_patches": len(patches),
            "n_atxt1_total": n_atxt1_total,
            "n_atxt1_before_stop": n_atxt1_before_stop,
            "stop_sent_at_s": round(stop_sent_at, 2) if stop_sent_at else None,
            "stopped_seen_at_s": round(stopped_seen_at, 2)
                                  if stopped_seen_at else None,
            "stop_latency_s": round(stopped_seen_at - stop_sent_at, 2)
                              if stop_sent_at and stopped_seen_at else None,
            "partial_answer_shown": (a1["props"].get("text") or "")
                                    if a1 else None,
            "badge0": b0["props"].get("text") if b0 else None,
            "badge1": b1["props"].get("text") if b1 else None,
            "total_s": round(time.perf_counter() - t0, 2),
        },
    }


def main() -> int:
    import asyncio
    for p in (HOST_PORT,):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[qa_stop] FAIL: 端口 {p} 被占用")
            return 1
    srv = start_host()
    try:
        result = asyncio.run(run_probe())
        if "checks" not in result:      # 红形状：形状没出现（超时/error 帧）
            print(f"[qa_stop] FAIL: {result.get('error')} "
                  f"{result.get('detail') or result.get('error_frame')}")
            out = Path("reports") / (
                f"qa_stream_stop_{time.strftime('%Y%m%d_%H%M%S')}.json")
            out.write_text(json.dumps(result, ensure_ascii=False, indent=1,
                                      default=str))
            print(f"[qa_stop] -> FAIL {out}")
            return 1
        for k, v in result["checks"].items():
            print(f"[qa_stop] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[qa_stop] atxt1 {d['n_atxt1_before_stop']} 条(停前)/"
              f"{d['n_atxt1_total']} 条(全程), 停止延迟 "
              f"{d.get('stop_latency_s')}s, 停前已显示: "
              f"{(d.get('partial_answer_shown') or '')[:30]}")
        out = Path("reports") / (
            f"qa_stream_stop_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[qa_stop] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()


if __name__ == "__main__":
    sys.exit(main())
