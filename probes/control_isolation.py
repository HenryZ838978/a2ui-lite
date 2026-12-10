"""多会话控件状态隔离门（M64）。

control_panel 模板实例有状态（_power/_vol/_mode/_note/_committed）。
server 每次 session.open 都 `TEMPLATES[id]()` 新实例（CleanSweep 的
_trash 同理依赖此）——但多会话交叉交互互不串扰从未端到端验证过。
若实例被共享（例如误改类级属性），A 锅的开关会污染 B 锅的回显。

剧本：3 个 control_panel 会话 A/B/C —— A toggle 开 + slider 90；
B select 高 + submit 备注；C 全程不动。断言：
  - A 树只反映 A 的交互，B 树只反映 B 的，C 树保持初值不动；
  - 交互后 A/B 各自再交互一次，状态继续各自独立（无累积串扰）；
  - 三条流 seq 各自连续；零 error。

跑法：.venv/bin/python probes/control_isolation.py
输出：reports/control_isolation_<ts>.json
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

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8966
FAKE_MODEL_PORT = 8896
URL = f"ws://localhost:{HOST_PORT}/a2ui"


def find_node(tree: dict, nid: str) -> dict | None:
    if tree["id"] == nid:
        return tree
    for c in tree.get("children", []):
        n = find_node(c, nid)
        if n:
            return n
    return None


async def drive(sid: str, actions: list[tuple]) -> tuple[dict, list[int], list]:
    """开一个 control_panel 会话，按序执行 (node, event, value) 交互，
    返回 (最终树, patch seq 列表, error 帧)。"""
    import asyncio

    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "control_panel", "params": {}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=1.2)))
            except (asyncio.TimeoutError, TimeoutError):
                break
        errors = [f for f in frames if f["type"] == "error"]
        tree = [f for f in frames if f["type"] == "frame.initial"][0]["root"]
        seqs = []
        for f in frames:
            if f["type"] == "frame.patch":
                seqs.append(f["seq"])
                apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
        for node, event, value in actions:
            await ws.send(json.dumps({"type": "interaction", "session_id": sid,
                                      "node_id": node, "event": event,
                                      "value": value}))
            while True:
                try:
                    f = json.loads(await asyncio.wait_for(ws.recv(), 0.8))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                if f["type"] == "error":
                    errors.append(f)
                elif f["type"] == "frame.patch":
                    seqs.append(f["seq"])
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)
    return tree, seqs, errors


async def main_async() -> tuple[bool, dict]:
    ts = time.strftime("%H%M%S")
    # A：toggle 开 + slider 90，然后 select 低（验证状态持续独立）
    tree_a, seq_a, err_a = await drive(
        f"s_isoA_{ts}",
        [("tg_power", "toggle", True), ("sl_vol", "change", 90),
         ("sel_mode", "change", "低")])
    # B：select 高 + submit 备注，然后 slider 10
    tree_b, seq_b, err_b = await drive(
        f"s_isoB_{ts}",
        [("sel_mode", "change", "高"), ("tf_note", "submit", "B 锅的备注"),
         ("sl_vol", "change", 10)])
    # C：全程不动
    tree_c, seq_c, err_c = await drive(f"s_isoC_{ts}", [])

    def prop(tree, nid, k):
        n = find_node(tree, nid)
        return n["props"].get(k) if n else None

    checks = {
        # A 只反映 A：开 / 90 / 低，A 的交互没漏进别人
        "a_state": (prop(tree_a, "tg_power", "value") is True
                    and prop(tree_a, "sl_vol", "value") == 90
                    and prop(tree_a, "sel_mode", "value") == "低"),
        # B 只反映 B：档位高 / B 备注 / 音量 10；B 的 toggle 仍是关（没被 A 污染）
        "b_state": (prop(tree_b, "tg_power", "value") is False
                    and prop(tree_b, "sl_vol", "value") == 10
                    and prop(tree_b, "sel_mode", "value") == "高"
                    and prop(tree_b, "tf_note", "value") == "B 锅的备注"),
        # C 全程初值（A/B 的交互一点都没漏进来）
        "c_untouched": (prop(tree_c, "tg_power", "value") is False
                        and prop(tree_c, "sl_vol", "value") == 30
                        and prop(tree_c, "sel_mode", "value") == "中"
                        and prop(tree_c, "tf_note", "value") == ""),
        # echo 各自一致
        "a_echo": "档位=低" in (prop(tree_a, "st_echo", "text") or ""),
        "b_echo": "档位=高" in (prop(tree_b, "st_echo", "text") or "")
                  and "音量=10" in (prop(tree_b, "st_echo", "text") or ""),
        "c_echo": "音量=30" in (prop(tree_c, "st_echo", "text") or ""),
        "seq_contiguous": all(
            s == list(range(1, len(s) + 1)) for s in (seq_a, seq_b, seq_c)),
        "zero_error": not (err_a or err_b or err_c),
    }
    detail = {"n_patches": {"a": len(seq_a), "b": len(seq_b), "c": len(seq_c)}}
    return all(checks.values()), {"checks": checks, "detail": detail,
                                  **detail}


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "隔离不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_control_isolation.log", "w")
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
            print("[iso] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok, report = asyncio.run(main_async())
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        fake.server_close()
        log.close()

    report["pass"] = ok
    out = Path("reports") / f"control_isolation_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in report["checks"].items():
        print(f"[iso] {k:<18} {'PASS' if v else 'FAIL'}")
    print(f"patches A/B/C = {report['detail']['n_patches']}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
