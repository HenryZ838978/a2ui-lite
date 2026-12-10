"""探针共享的 OpenAI 兼容假模型 helper（M50）。

model_qa 改走 chat_stream（请求体带 stream: true）后，各探针自带的
HTTP 假模型端点必须按 OpenAI SSE 分块回，否则 ModelClient 解析出
0 个 delta、答案为空、badge 判据全塌（M50 首轮回归 4 探针 FAIL 的
根因）。分流逻辑收敛在这里；时序（sleep/计数/故障切换）留在各探针
自己的 do_POST 里——先调 wants_stream 读掉请求体，再 sleep，最后
send_openai。
"""
from __future__ import annotations

import json


def wants_stream(handler) -> bool:
    """读请求体判断 stream 字段（do_POST 里第一个调用，替代裸 read）。"""
    raw = handler.rfile.read(
        int(handler.headers.get("Content-Length", 0)))
    try:
        return bool(json.loads(raw or b"{}").get("stream"))
    except (json.JSONDecodeError, ValueError):
        return False


def send_openai(handler, answer: str, stream: bool,
                prompt_tokens: int = 10, completion_tokens: int = 8) -> None:
    """按请求的流式/非流式回 OpenAI 兼容响应。

    流式：答案按 6 字符切块 SSE（块间无 sleep——时序由调用方的
    sleep 控制，TTFT 语义与旧一次性路径一致）；末尾带 usage 的
    chunk + [DONE]（include_usage 记账路径也覆盖）。
    """
    if stream:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        for i in range(0, len(answer), 6):
            d = json.dumps({"choices": [
                {"delta": {"content": answer[i:i + 6]}}]})
            handler.wfile.write(f"data: {d}\n\n".encode())
        d = json.dumps({"choices": [{"delta": {}}],
                        "usage": {"prompt_tokens": prompt_tokens,
                                  "completion_tokens": completion_tokens}})
        handler.wfile.write(f"data: {d}\n\ndata: [DONE]\n\n".encode())
        return
    body = json.dumps({
        "choices": [{"message": {"content": answer}}],
        "usage": {"prompt_tokens": prompt_tokens,
                  "completion_tokens": completion_tokens},
    }).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_models(handler) -> None:
    """GET /v1/models 的最小健康响应（M52 后台健康探针打的端点）。"""
    body = json.dumps({"data": []}).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
