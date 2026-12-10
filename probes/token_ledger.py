"""token 账本对照门：同一摘要任务，chat 散文路径 vs A2UI JSON 路径。

口径（GOAL：token 比 ≤50%）：
- chat 路径：让模型对同一段文本写摘要**段落**（模拟聊天窗口流式全文）。
- A2UI 路径：让模型输出结构化 JSON slot（text_summary 模板同款 prompt）。
- ratio = A2UI completion_tokens / chat completion_tokens。
- 各 3 轮取中位；usage 从服务端 /v1 返回取（不是估算）。
跑法：.venv/bin/python probes/token_ledger.py
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

URL = "http://localhost:8800/v1/chat/completions"
MODEL = os.environ.get("A2UI_MODEL_ID", "Qwen3-4B-4bit")

TEXT = (
    "清灶是一个本机后台任务料理台：每个长任务是一锅，tab 即锅，实时看到火候。"
    "关键动作弹出原生审批卡，确认后才动手。host server 负责 session 管理、"
    "模板剧本与 patch 生产；App 端只用 SwiftUI 原生组件渲染组件流，初始帧之后"
    "只收增量 patch。")

CHAT_PROMPT = (
    "帮我总结下面的文本：列出要点、一句话结论、风险提示，用正常的聊天回复写出来。\n\n"
    + TEXT)
A2UI_PROMPT = (
    "把下面的文本压缩成 JSON，格式："
    '{"points": ["...", "..."], "conclusion": "一句话", "risks": ["..."]}'
    "。points 2-4 条（每条 ≤15 字）、conclusion ≤20 字、"
    "risks 0-2 条（每条 ≤12 字），全部用中文。只输出 JSON。\n\n" + TEXT)


def call(prompt: str) -> dict:
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 400, "stream": False, "temperature": 0.3,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read())
    return {"completion": d["usage"]["completion_tokens"],
            "prompt": d["usage"]["prompt_tokens"],
            "content": d["choices"][0]["message"]["content"]}


def main() -> int:
    chat_runs = [call(CHAT_PROMPT) for _ in range(3)]
    a2ui_runs = [call(A2UI_PROMPT) for _ in range(3)]
    chat_med = statistics.median(r["completion"] for r in chat_runs)
    a2ui_med = statistics.median(r["completion"] for r in a2ui_runs)
    ratio = a2ui_med / chat_med
    report = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "chat_completion_tokens_median": chat_med,
        "a2ui_completion_tokens_median": a2ui_med,
        "token_ratio": round(ratio, 3),
        "gate_ratio_le_50pct": ratio <= 0.5,
        "chat_sample": chat_runs[0]["content"][:120],
        "a2ui_sample": a2ui_runs[0]["content"][:120],
    }
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/token_ledger_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ratio <= 0.5 else 1


if __name__ == "__main__":
    sys.exit(main())
