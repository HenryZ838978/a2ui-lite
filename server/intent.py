"""模型输出 → A2UI 意图（ops）的解析、修复、降级。

铁律：小模型 JSON 不稳 —— 校验 + 修复 + 降级，永远不抛异常断流。
proto.sanitize_patch 是最后一道闸；本模块只负责把「模型文本」变成「像 ops 的东西」。
"""
from __future__ import annotations

import json
import re
from typing import Any

from proto.a2ui import sanitize_patch


def extract_json(text: str) -> Any:
    """从模型输出里抠出 JSON。容忍：markdown 围栏、前后废话、思考段。

    返回解析结果或 None（不抛异常）。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    # 去 markdown 代码围栏
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text)
    candidates = list(fenced) + [text]
    # 若混入 <think:> 段，优先取其后正文
    for c in candidates:
        c = c.strip()
        # 直接整体解析。M69：json 解码器对超深嵌套也抛 RecursionError
        # （病态深树模型输出红点）——接住当「解析不出」，走降级路径，
        # 铁律「任意输入不抛异常」在 parse 层恢复
        try:
            return json.loads(c)
        except (json.JSONDecodeError, ValueError, RecursionError):
            pass
        # 抠第一个 JSON 数组或对象
        for pat in (r"\[[\s\S]*\]", r"\{[\s\S]*\}"):
            m = re.search(pat, c)
            if m:
                try:
                    return json.loads(m.group(0))
                except (json.JSONDecodeError, ValueError, RecursionError):
                    continue
    return None


def parse_ops(text: str) -> list[dict]:
    """模型文本 → 清洗后的 ops 列表（可能为空，不抛异常）。"""
    data = extract_json(text)
    if isinstance(data, dict):
        # 允许 {"ops": [...]} 包装
        if isinstance(data.get("ops"), list):
            data = data["ops"]
        else:
            data = [data]
    return sanitize_patch(data)


def degrade_to_text(text: Any) -> list[dict]:
    """降级路径：模型输出完全解析不出 ops 时，把原文装进一个 text 节点。

    返回 add op（parent 由调用方改写）；保持流不断。
    fuzz 契约：任意输入（非 str 也含）都不抛异常——非 str 序列化展示。
    """
    if not isinstance(text, str):
        text = "" if text is None else json.dumps(text, ensure_ascii=False)
    body = (text or "").strip()[:2000] or "（模型输出为空）"
    return [{"op": "add", "parent": "", "index": 999,
             "node": {"type": "text", "id": "model_raw", "props": {"text": body}}}]


# ---------------------------------------------------------------- 流式渐进提取
# M49：模型流式输出（SSE delta）期间的渐进解析。模型被要求输出
# {"points": [...], "conclusion": "...", "risks": [...]}（TextSummary
# 的 prompt），客户端逐 chunk 收到**截断的** JSON 文本——这里每次对
# 当前 buffer 全量重扫（n 是几百字符级别，重扫比增量状态机简单且
# 无状态可错），在「元素完成边界」产出增量：
#   - points/risks：数组里引号已闭合的字符串元素 → 完整值；
#   - conclusion：引号闭合 → 完整值；未闭合 → 已收部分的近似显示
#     （末尾可能悬着半截转义，截到能安全反转义为止）。
# fuzz 契约与 extract_json 同：任意输入不抛异常。

_CONCLUSION_KEYS = ("points", "conclusion", "risks")


def _scan_string(buf: str, i: int) -> tuple[str, int, bool]:
    """从 buf[i]（应为 `"`）扫一个 JSON 字符串。

    返回 (值或已收部分, 下一位置, 是否闭合)。不抛异常。
    """
    if i >= len(buf) or buf[i] != '"':
        return "", i, False
    out: list[str] = []
    j = i + 1
    closed = False
    while j < len(buf):
        c = buf[j]
        if c == "\\":
            if j + 1 >= len(buf):
                break                    # 转义字符被截断——丢弃
            out.append(buf[j:j + 2])    # 连转义一起收，闭合后统一 loads
            j += 2
            continue
        if c == '"':
            closed = True
            j += 1
            break
        out.append(c)
        j += 1
    raw = "".join(out)
    if not closed:
        # 近似显示：把末尾悬空的转义截掉后尽量反转义
        while raw.endswith("\\"):
            raw = raw[:-1]
        try:
            return json.loads(f'"{raw}"'), j, False
        except (json.JSONDecodeError, ValueError):
            return raw, j, False
    try:
        return json.loads(f'"{raw}"'), j, True
    except (json.JSONDecodeError, ValueError):
        return raw, j, True


def extract_stream_slots(buf: str, keys: tuple[str, ...] = _CONCLUSION_KEYS
                         ) -> dict:
    """从可能截断的模型输出里渐进提取 {key: 值}。

    keys 决定提取哪些槽：list 槽返回「已完成元素列表」；str 槽在未闭合
    时返回已收部分（近似反转义）。找不到结构时返回空 dict——调用方
    拿不到新东西就不 emit，流尽后再走一次性 extract_json 终局纠偏。
    """
    out: dict = {}
    if not isinstance(buf, str):
        return out
    start = buf.find("{")
    if start < 0:
        return out
    buf = buf[start:]
    i, n = 0, len(buf)
    while i < n:
        # 找下一个 "key"
        q = buf.find('"', i)
        if q < 0:
            break
        key, j, closed = _scan_string(buf, q)
        if not closed or key not in keys or key in out:
            i = j
            continue
        # 跳空白找冒号后的值
        k = j
        while k < n and buf[k] in " \t\r\n":
            k += 1
        if k >= n or buf[k] != ":":
            i = j
            continue
        k += 1
        while k < n and buf[k] in " \t\r\n":
            k += 1
        if k >= n:
            break                        # 值还没开始到
        if buf[k] == '"':                # str 槽
            val, k2, closed2 = _scan_string(buf, k)
            out[key] = val
            i = k2
        elif buf[k] == "[":             # list 槽：收集已完成元素
            items: list[str] = []
            p = k + 1
            while p < n and buf[p] in " \t\r\n,":
                p += 1
            while p < n and buf[p] != "]":
                if buf[p] == '"':
                    s, p2, c2 = _scan_string(buf, p)
                    if c2:
                        items.append(s)
                    p = p2
                    while p < n and buf[p] in " \t\r\n,":
                        p += 1
                else:
                    p += 1               # 数字/嵌套对象：跳过（本形状不含）
            out[key] = items
            i = p + 1 if p < n else p
        else:
            i = j                        # 数字/true 等：跳过这个 key
            continue
    return out
