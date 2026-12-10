"""模型输出 intent 解析压力门（M27）：小模型抽风时解析永不崩、流永不断。

intent.py 的契约是「校验 + 修复 + 降级，永远不抛异常断流」。已有单测
覆盖典型修复路径；这里两层加压：

A. 属性级 fuzz（进程内，180+ 例随机畸形输入）：
   extract_json / parse_ops / degrade_to_text 对任意输入（随机截断的
   JSON、垃圾字符注入、纯随机串、非 str 类型、深嵌套、100KB 超长）
   永不抛异常，parse_ops 永远返回 list。
   （红测抓到真 bug：degrade_to_text(42)/({}) 对非 str 崩 .strip()，
   已修：非 str 序列化展示。）

B. 端到端（隔离 host :8920 + 坏假模型 :8890）：
   8 种代表性畸形输出逐个跑 text_summary：截断 JSON / 垃圾 token 注入 /
   markdown 围栏 / 思考段包裹 / {"ops": [...]} 包装 / 纯散文 / 空串 /
   100KB 超长。验证：skeleton 全被内容覆盖（降级也是内容）、seq 连续、
   0 error 帧、server 活着。

跑法：.venv/bin/python probes/intent_fuzz.py
输出：reports/intent_fuzz_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import string
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8890
HOST_PORT = 8920

# 端到端的 8 种畸形输出
GOOD_OPS = json.dumps([
    {"points": ["要点一", "要点二"], "conclusion": "结论。",
     "risks": ["风险一"]}])
MALFORMED = [
    ("truncated", GOOD_OPS[:30]),
    ("garbage_injected", GOOD_OPS.replace('"要点一"', '"要点<>\x00一```\\')),
    ("markdown_fence", "```json\n" + GOOD_OPS + "\n```"),
    ("think_wrap", "<think让我想想</think" + GOOD_OPS),
    ("ops_wrapper", json.dumps({"ops": [{"points": ["x"]}]})),
    ("prose", "这不是 JSON，就是模型闲聊。今天天气不错。"),
    ("empty", ""),
    ("huge", "x" * 100_000),
]

SLOTS = ("points", "conclusion", "risks")


def property_fuzz() -> int:
    """A. 属性级：返回失败数（0 = 全过）。"""
    sys.path.insert(0, str(ROOT))
    from server.intent import extract_json, parse_ops, degrade_to_text

    random.seed(20261203)
    ok_ops = json.dumps([{"op": "add", "parent": "q1", "index": 0,
                         "node": {"type": "text", "id": "a1",
                                  "props": {"text": "好答案"}}}])
    cases: list[tuple[str, object]] = []
    for cut in (1, 5, 12, 30, len(ok_ops) // 2, len(ok_ops) - 2):
        cases.append(("truncate", ok_ops[:cut]))
    for _ in range(60):
        pos = random.randrange(len(ok_ops))
        cases.append(("garbage", ok_ops[:pos] + "".join(
            random.choice("<>\x00\n\r\t``\"'\\")
            for _ in range(random.randrange(1, 20))) + ok_ops[pos:]))
    cases += [("random", "".join(random.choice(string.printable)
                                 for _ in range(random.randrange(0, 500))))
              for _ in range(100)]
    cases += [("types", x) for x in
              [None, 42, [], {}, "", "   ", {"ops": "notalist"},
               {"ops": None}, {"op": 1}]]
    cases.append(("deep", "[" * 300 + "]" * 300))
    cases.append(("long", "[" + json.dumps(
        {"op": "add", "parent": "x", "index": 0,
         "node": {"type": "text", "id": "i", "props": {"text": "y" * 100000}}})
        + "]"))

    fails = []
    for tag, c in cases:
        try:
            r = parse_ops(c)
            if not isinstance(r, list):
                fails.append((tag, "parse_ops not list"))
            extract_json(c)
        except Exception as e:  # noqa: BLE001
            fails.append((tag, f"{type(e).__name__}: {e}"))
        try:
            r = degrade_to_text(c)
            if not (isinstance(r, list) and len(r) == 1):
                fails.append((tag, "degrade not 1 op"))
        except Exception as e:  # noqa: BLE001
            fails.append((tag, f"degrade {type(e).__name__}: {e}"))
    return len(fails), len(cases)


class BadModel(BaseHTTPRequestHandler):
    """按请求序号返回第 n 种畸形输出（循环）。"""
    counter = 0
    lock = threading.Lock()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        with BadModel.lock:
            BadModel.counter += 1
            n = BadModel.counter
        tag, content = MALFORMED[(n - 1) % len(MALFORMED)]
        body = json.dumps({
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def main() -> int:
    n_fails, n_cases = property_fuzz()
    print(f"[fuzz] A 属性级: {n_cases} 例, {n_fails} 失败 -> "
          f"{'PASS' if n_fails == 0 else 'FAIL'}")

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), BadModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/intent_fuzz_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[fuzz] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        async def run() -> dict:
            import websockets
            url = f"ws://localhost:{HOST_PORT}/a2ui"
            run_tag = time.strftime("%H%M%S")
            per_case = {}
            for i, (tag, _) in enumerate(MALFORMED):
                sid = f"fz_{run_tag}_{i}"
                async with websockets.connect(url) as ws:
                    await ws.send(json.dumps({
                        "type": "session.open", "session_id": sid,
                        "template": "text_summary", "params": {}}))
                    frames = []
                    deadline = asyncio.get_running_loop().time() + 8
                    while True:
                        left = deadline - asyncio.get_running_loop().time()
                        if left <= 0:
                            break
                        try:
                            frames.append(json.loads(
                                await asyncio.wait_for(ws.recv(), timeout=left)))
                        except (asyncio.TimeoutError, TimeoutError):
                            break
                inits = [f for f in frames if f["type"] == "frame.initial"]
                tree = inits[0]["root"] if inits else None
                sys.path.insert(0, str(ROOT))
                from proto.a2ui import apply_patch, sanitize_patch
                for f in frames:
                    if f["type"] == "frame.patch":
                        apply_patch(tree, sanitize_patch(f["ops"]),
                                    copy_tree=False)
                seqs = [f["seq"] for f in frames
                        if f["type"] == "frame.patch"]
                errors = [f for f in frames if f.get("type") == "error"]
                ids = {n["id"] for n in walk(tree)} if tree else set()
                # skeleton 全部被覆盖 + 每个 slot 有 txt_ 内容
                skel_gone = all(f"skel_{s}" not in ids for s in SLOTS)
                has_content = any(i.startswith(f"txt_") for i in ids)
                done = any(n.get("props", {}).get("label") == "完成"
                           for n in walk(tree) if n["type"] == "progress")
                per_case[tag] = {
                    "skeleton_replaced": skel_gone,
                    "content_present": has_content,
                    "progress_done": done,
                    "seq_continuous":
                        seqs == list(range(1, len(seqs) + 1)),
                    "no_error": not errors,
                }
            return per_case

        per_case = asyncio.run(run())

        all_b_ok = all(all(v.values()) for v in per_case.values())
        checks = {
            "property_fuzz_never_raises": n_fails == 0,
            "e2e_all_slots_filled": all(
                v["skeleton_replaced"] and v["content_present"]
                for v in per_case.values()),
            "e2e_progress_done": all(v["progress_done"]
                                     for v in per_case.values()),
            "e2e_seq_continuous": all(v["seq_continuous"]
                                      for v in per_case.values()),
            "e2e_no_error_frames": all(v["no_error"] for v in per_case.values()),
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"intent_fuzz_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "property_cases": n_cases, "property_fails": n_fails,
            "e2e": per_case,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[fuzz] {k}: {'PASS' if v else 'FAIL'}")
        bad = {t: v for t, v in per_case.items() if not all(v.values())}
        if bad:
            print(f"[fuzz] B 端到端失败场景: {list(bad)}")
        print(f"[fuzz] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
