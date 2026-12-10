"""M0 延迟基线探针：TTFT + tps，3 次取中位。

测法（写进 STATE.md 的数字口径）：
- TTFT：从请求发出到第一个带 content 的 SSE delta 的墙钟差（毫秒）。
- tps：completion_tokens / (最后一 token 到达 - TTFT 起点)。
- 请求：localhost:8800，stream=true，max_tokens=64，enable_thinking=false，
  prompt「用一句话说明什么是 WebSocket。」（中文，18 prompt tokens）。
跑法：.venv/bin/python probes/latency_probe.py
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

MODEL = os.environ.get("A2UI_MODEL_ID", "Qwen3-4B-4bit")
URL = "http://localhost:8800/v1/chat/completions"
PROMPT = "用一句话说明什么是 WebSocket。"


def once() -> dict:
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": 64, "stream": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = None
    ntok = 0
    t_last = None
    with urllib.request.urlopen(req, timeout=120) as r:
        for line in r:
            line = line.strip()
            if not line.startswith(b"data: "):
                continue
            payload = line[6:]
            if payload == b"[DONE]":
                break
            d = json.loads(payload)
            delta = (d.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content"):
                if ttft is None:
                    ttft = time.perf_counter() - t0
                ntok += 1
                t_last = time.perf_counter()
    total = (t_last or t0) - t0
    return {"ttft_ms": (ttft or total) * 1000, "tokens": ntok,
            "total_s": total, "tps": ntok / total if total > 0 else 0}


def main() -> int:
    runs = [once() for _ in range(3)]
    for i, r in enumerate(runs):
        print(f"run{i+1}: ttft={r['ttft_ms']:.0f}ms tokens={r['tokens']} "
              f"total={r['total_s']:.2f}s tps={r['tps']:.1f}")
    print(f"MEDIAN: ttft={statistics.median(r['ttft_ms'] for r in runs):.0f}ms "
          f"tps={statistics.median(r['tps'] for r in runs):.1f} "
          f"tokens={statistics.median(r['tokens'] for r in runs):.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
