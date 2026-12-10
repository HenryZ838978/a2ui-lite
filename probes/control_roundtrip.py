"""交互控件全回路门（M61）。

control_panel 模板（本地确定性，不碰模型）：toggle / slider / select /
text_field / button 五类原生控件逐个交互，每次 server 必须应答
frame.patch——控件节点值 replace（权威回显）+ 回显 status 行更新。
seq 全程连续、零 error 帧。

App 端（Renderer.swift）本门不直接驱动（无人值守无法合成控件手势）：
select/slider/text_field 的回发与 toggle 同一 interact(value) 通道，
协议端到端在本门证明；App 侧 Binding 改动走编译 + 既有 toggle/slider
同型代码路径。

跑法：.venv/bin/python probes/control_roundtrip.py
输出：reports/control_roundtrip_<ts>.json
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
HOST_PORT = 8964
FAKE_MODEL_PORT = 8899
SID = f"s_ctl_{time.strftime('%H%M%S')}"
URL = f"ws://localhost:{HOST_PORT}/a2ui"


def find_node(tree: dict, nid: str) -> dict | None:
    if tree["id"] == nid:
        return tree
    for c in tree.get("children", []):
        n = find_node(c, nid)
        if n:
            return n
    return None


async def main_async() -> tuple[bool, dict]:
    import asyncio

    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "checks": {}, "detail": {"frames": []}}
    async with websockets.connect(URL) as ws:
        async def interact(node: str, event: str, value=None) -> list[dict]:
            msg = {"type": "interaction", "session_id": SID,
                   "node_id": node, "event": event}
            if value is not None:
                msg["value"] = value
            await ws.send(json.dumps(msg))
            frames = []
            while True:
                try:
                    frames.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=0.6)))
                except (asyncio.TimeoutError, TimeoutError):
                    return frames

        await ws.send(json.dumps({"type": "session.open", "session_id": SID,
                                  "template": "control_panel",
                                  "params": {}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=1.5)))
            except (asyncio.TimeoutError, TimeoutError):
                break

        errors = [f for f in frames if f["type"] == "error"]
        report["detail"]["open_errors"] = errors
        inits = [f for f in frames if f["type"] == "frame.initial"]
        if not inits:
            report["checks"]["session_open"] = False
            return False, report
        report["checks"]["session_open"] = True

        tree = inits[0]["root"]
        seqs: list[int] = []

        def apply(frames_in: list[dict]) -> None:
            for f in frames_in:
                if f["type"] == "frame.patch":
                    seqs.append(f["seq"])
                    apply_patch(tree, sanitize_patch(f["ops"]),
                                copy_tree=False)

        apply(frames[1:])
        want = {"tg_power": "toggle", "sl_vol": "slider", "sel_mode": "select",
                "tf_note": "text_field", "btn_commit": "button",
                "st_echo": "status"}
        report["checks"]["initial_controls_present"] = all(
            find_node(tree, nid) and find_node(tree, nid)["type"] == t
            for nid, t in want.items())

        # ---- 五控件逐个交互，每个都要求 server 应答回显
        # toggle：关 → 开（bool 值）
        fs = await interact("tg_power", "toggle", True)
        apply(fs)
        n = find_node(tree, "tg_power")
        echo = (find_node(tree, "st_echo") or {}).get("props", {}).get("text", "")
        report["checks"]["toggle_roundtrip"] = (
            n is not None and n["props"].get("value") is True
            and "开" in echo)

        # slider：change 数值
        fs = await interact("sl_vol", "change", 77)
        apply(fs)
        n = find_node(tree, "sl_vol")
        echo = (find_node(tree, "st_echo") or {}).get("props", {}).get("text", "")
        report["checks"]["slider_roundtrip"] = (
            n is not None and n["props"].get("value") == 77
            and "77" in echo)

        # select：change 选项（此前 App 端是 .constant 死控件）
        fs = await interact("sel_mode", "change", "高")
        apply(fs)
        n = find_node(tree, "sel_mode")
        echo = (find_node(tree, "st_echo") or {}).get("props", {}).get("text", "")
        report["checks"]["select_roundtrip"] = (
            n is not None and n["props"].get("value") == "高"
            and "档位=高" in echo)

        # text_field：submit 带值（此前 App 端 onSubmit 不带 value）
        fs = await interact("tf_note", "submit", "明早大扫除")
        apply(fs)
        echo = (find_node(tree, "st_echo") or {}).get("props", {}).get("text", "")
        report["checks"]["textfield_roundtrip"] = "明早大扫除" in echo

        # button：tap 提交
        fs = await interact("btn_commit", "tap")
        apply(fs)
        echo = (find_node(tree, "st_echo") or {}).get("props", {}).get("text", "")
        report["checks"]["button_roundtrip"] = "已提交" in echo

        # ---- 协议不变量
        report["checks"]["seq_contiguous"] = seqs == list(range(1, len(seqs) + 1))
        report["checks"]["zero_error_frames"] = not errors
        report["detail"]["n_patches"] = len(seqs)
        report["detail"]["final_echo"] = echo
        ok = all(report["checks"].values())
        return ok, report


def main() -> int:
    # 孤儿检查（PITFALLS#20）：端口被占先清
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "控制面板不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_control_roundtrip.log", "w")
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
            print("[ctl] FAIL: 隔离 server 没起来")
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
    out = Path("reports") / f"control_roundtrip_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in report["checks"].items():
        print(f"[ctl] {k:<28} {'PASS' if v else 'FAIL'}")
    print(f"patches={report['detail'].get('n_patches', 0)} "
          f"echo='{report['detail'].get('final_echo', '')}'")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
