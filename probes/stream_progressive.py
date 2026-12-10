"""模型流式渐进 patch 门（M49）：SSE delta → 截断 JSON 渐进提取 →
逐元素 patch——服务端不等完整响应，要点逐条出现、结论打字机式生长。

M48 之前 TextSummary 是「模型憋完整 JSON → 一次性大 patch」：TTFT 之后
用户盯着 skeleton 干等整个生成时长。M49 改为流式：ModelClient.chat_stream
（SSE keepalive/data 解析）+ extract_stream_slots（截断 JSON 的元素完成
边界提取）+ 模板渐进 diff emit；流尽后一次性 extract_json 终局纠偏，
非 JSON 输出的降级路径不变。

判据（隔离 host + 真模型 :8800）：
  1. progressive_patches：内容类 patch（含 txt_* add/replace 的帧）
     ≥4 条——条数而非 ops 数（旧代码一次性 7 个 ops 挤在 1 条 patch
     里，条数才分得清渐进与憋尾）；
  2. first_content_early：首条内容 patch 时刻 ≤ 总时长的 0.8
     （流式真在前移，不是尾部抖动）；
  3. final_tree_complete：终态 points ≥2、conclusion 非空、skeleton
     全无、pg=1.0；
  4. seq_contiguous：渐进 patch 的 seq 全程连续；
  5. no_errors：0 error 帧。

跑法：.venv/bin/python probes/stream_progressive.py
输出：reports/stream_progressive_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8944
REAL_MODEL_PORT = 8800
URL = f"ws://localhost:{HOST_PORT}/a2ui"
TIMEOUT = 120


def walk(n: dict):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def start_host() -> subprocess.Popen:
    log = open("logs/stream_progressive_host.log", "w")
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
    async with websockets.connect(URL, max_size=1 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": "m49",
                                  "template": "text_summary",
                                  "params": {}}))
        patches = []          # (时刻, frame)
        tree = None
        while True:
            f = json.loads(await asyncio.wait_for(ws.recv(), timeout=TIMEOUT))
            typ = f.get("type")
            if typ == "frame.initial":
                tree = f["root"]
            elif typ == "frame.patch":
                patches.append((time.perf_counter() - t0, f))
                if f.get("session_id") == "m49":
                    # copy_tree=False：树是探针自己的，原位维护
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)
                    # 终局信号：pg 完成出现在任何 patch 里
                    if any(op.get("node", {}).get("props", {}).get("value")
                           == 1.0
                           and op.get("node", {}).get("id") == "pg"
                           for op in f["ops"]):
                        break
            elif typ == "error":
                return {"pass": False,
                        "error_frame": f,
                        "detail": {"n_patches": len(patches)}}

    total = time.perf_counter() - t0
    # 内容 ops（计数用）与内容 patch 时刻（渐进性用——旧代码一次性
    # 出 7 个 ops 在同 1 条 patch 里，条数才分得清渐进与憋尾）
    content = [(t, f) for t, f in patches
               for op in f["ops"]
               if op.get("op") in ("add", "replace")
               and str(op.get("node", {}).get("id", "")).startswith("txt_")]
    content_times = sorted({t for t, f in patches
                           if any(op.get("op") in ("add", "replace")
                                  and str(op.get("node", {}).get(
                                      "id", "")).startswith("txt_")
                                  for op in f["ops"])})
    seqs = [f["seq"] for _, f in patches]

    texts = [n["props"].get("text", "")
             for n in walk(tree) if n["type"] == "text"]
    all_ids = [n["id"] for n in walk(tree)]
    checks = {
        "progressive_patches": len(content_times) >= 4,
        "first_content_early": bool(content_times)
                                and content_times[0] <= 0.8 * total,
        "final_tree_complete": (
            sum(1 for _, f in content
                for op in f["ops"]
                if str(op.get("node", {}).get("id", "")
                       ).startswith("txt_points_")) >= 2
            and any("结论" in t or len(t) > 4 for t in texts)
            and not any(i.startswith("skel_") for i in all_ids)
            and any(n["id"] == "pg" and n["props"].get("value") == 1.0
                    for n in walk(tree))),
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "no_errors": True,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "n_patches": len(patches),
            "n_content_ops": len(content),
            "n_content_patches": len(content_times),
            "content_times_s": [round(t, 2) for t in content_times][:12],
            "first_content_s": round(content_times[0], 2)
                                if content_times else None,
            "total_s": round(total, 2),
            "n_texts": len(texts),
        },
    }


def main() -> int:
    import asyncio
    for p in (HOST_PORT,):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[stream] FAIL: 端口 {p} 被占用")
            return 1
    srv = start_host()
    try:
        result = asyncio.run(run_probe())
        for k, v in result["checks"].items():
            print(f"[stream] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[stream] {d['n_content_patches']} 条内容 patch "
              f"({d['n_content_ops']} ops) / {d['n_patches']} 总, "
              f"首内容 {d.get('first_content_s')}s, "
              f"总时长 {d.get('total_s')}s")
        out = Path("reports") / (
            f"stream_progressive_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[stream] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()


if __name__ == "__main__":
    sys.exit(main())
