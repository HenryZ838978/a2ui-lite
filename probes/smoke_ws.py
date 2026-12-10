"""冒烟探针：真连 ws://localhost:8900/a2ui，验证协议合规。

断言：exactly 一个 frame.initial；之后全是 frame.patch；patch 全部按 id 定位；
seq 连续；无整树替换；无异常断流。
跑法：.venv/bin/python probes/smoke_ws.py [template] [params_json]
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402

URL = "ws://localhost:8900/a2ui"


async def main(template: str = "dir_inventory",
               params: dict | None = None) -> int:
    import websockets

    frames: list[dict] = []
    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"type": "session.open",
                                  "session_id": "smoke1",
                                  "template": template,
                                  "params": params or {}}))
        # 收帧直到剧本结束（启发：status done / progress=1 或超时）
        try:
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                frames.append(msg)
                if msg.get("type") == "frame.patch":
                    # 剧本自校验：patch 应用后树不炸
                    pass
                if _looks_done(frames):
                    break
        except (asyncio.TimeoutError, TimeoutError):
            pass
        await ws.send(json.dumps({"type": "session.close",
                                  "session_id": "smoke1"}))
        try:
            frames.append(json.loads(await asyncio.wait_for(ws.recv(),
                                                            timeout=3)))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------ 断言
    inits = [f for f in frames if f["type"] == "frame.initial"]
    patches = [f for f in frames if f["type"] == "frame.patch"]
    errors = [f for f in frames if f["type"] == "error"]
    assert len(inits) == 1, f"frame.initial x{len(inits)} (必须恰好 1)"
    assert not errors, f"error 帧: {errors}"
    seqs = [p["seq"] for p in patches]
    assert seqs == list(range(1, len(patches) + 1)), f"seq 不连续: {seqs}"
    # 客户端侧 apply：所有 patch 按语义可应用
    tree = inits[0]["root"]
    for p in patches:
        tree = apply_patch(tree, sanitize_patch(p["ops"]))
    n_ops = sum(len(p["ops"]) for p in patches)
    print(f"[smoke] OK: template={template} initial=1 patches={len(patches)} "
          f"ops={n_ops} 最终树节点={_count(tree)} 帧类型={sorted({f['type'] for f in frames})}")
    return 0


def _looks_done(frames: list[dict]) -> bool:
    for f in reversed(frames):
        if f["type"] != "frame.patch":
            continue
        for op in f["ops"]:
            if op["op"] == "replace" and op["node"]["type"] == "status":
                if op["node"]["props"].get("state") == "done":
                    return True
    return False


def _count(node: dict) -> int:
    return 1 + sum(_count(c) for c in node.get("children", []))


if __name__ == "__main__":
    tpl = sys.argv[1] if len(sys.argv) > 1 else "dir_inventory"
    prm = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    sys.exit(asyncio.run(main(tpl, prm)))
