"""任务模板剧本（host server 内置）。

固定剧本 → 稳定对照（token 账本可比较 chat 路径 vs A2UI 路径）。
铁律：骨架先行 —— initial 帧带 skeleton 占位，模型结果到位后 replace，不许 late 重排。
模型只产意图（slot 名 + 文本），数据值由模板填充。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Awaitable, Callable

from server.intent import extract_json, extract_stream_slots, parse_ops

# ---------------------------------------------------------------- 框架


class Ctx:
    """模板运行上下文。emit(ops) 会立即清洗并作为 frame.patch 发给客户端。"""

    def __init__(self, emit: Callable[[list[dict]], Awaitable[None]], model):
        self.emit = emit
        self.model = model          # ModelClient 或 FakeModel（测试）


class Template:
    id: str = ""
    title: str = ""
    needs_model: bool = False

    def initial_tree(self, params: dict) -> dict:
        raise NotImplementedError

    async def run(self, ctx: Ctx, params: dict) -> None:
        """剧本主体：异步产生 ops。"""

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        """交互即时反馈（toggle 值、按钮确认位等）。返回 ops（可为空）。"""
        return []


def _col(node_id: str, children: list[dict], props: dict | None = None) -> dict:
    return {"type": "column", "id": node_id, "props": props or {},
            "children": children}


def _skeleton(node_id: str, lines: int = 1) -> dict:
    return {"type": "skeleton", "id": node_id,
            "props": {"kind": "text", "lines": lines}}


# ---------------------------------------------------------------- 模板 1：目录清单（纯本地，无模型）


class DirInventory(Template):
    """目录清单生成 —— 确定性本地任务，长列表压测用。"""

    id = "dir_inventory"
    title = "目录清单"
    needs_model = False

    def initial_tree(self, params: dict) -> dict:
        path = params.get("path", ".")
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": f"目录清单 · {path}", "level": 2}},
            {"type": "status", "id": "st",
             "props": {"state": "active", "text": "扫描中…"}},
            {"type": "column", "id": "rows", "props": {},
             "children": [_skeleton(f"skel_{i}", 1) for i in range(6)]},
        ])

    async def run(self, ctx: Ctx, params: dict) -> None:
        path = os.path.expanduser(params.get("path", "."))
        try:
            entries = sorted(os.listdir(path))
        except OSError as e:
            await ctx.emit([
                {"op": "replace", "target": "st",
                 "node": {"type": "status", "id": "st",
                          "props": {"state": "error", "text": str(e)}}}])
            return
        ops: list[dict] = []
        ops_bytes = 0   # 双门：行内容变重时 800 ops 也可能超 WS 消息上限
        for i in range(6):
            ops.append({"op": "remove", "target": f"skel_{i}"})
        for i, name in enumerate(entries):
            row = {"type": "row", "id": f"row_{i:04d}",
                   "props": {"gap": 8},
                   "children": [
                       {"type": "badge", "id": f"b_{i:04d}",
                        "props": {"text": "DIR" if os.path.isdir(
                            os.path.join(path, name)) else "FILE",
                            # 目录绿、文件蓝：扫一眼分得清
                            "tone": "ok" if os.path.isdir(
                                os.path.join(path, name)) else "info"}},
                       {"type": "text", "id": f"n_{i:04d}",
                        "props": {"text": name, "style": "body"}},
                   ]}
            ops.append({"op": "add", "parent": "rows", "index": i, "node": row})
            ops_bytes += len(name) + 180   # 行骨架的粗估序列化重量
            if len(ops) >= 800 or ops_bytes >= 600_000:
                # 分批发：单帧 5000 行会超 1MB（WebSocket 消息上限）；
                # 600KB 字节门兜住「行重」的场景（长名/重 props）
                await ctx.emit(ops)
                ops = []
                ops_bytes = 0
        ops.append({"op": "replace", "target": "st",
                    "node": {"type": "status", "id": "st",
                             "props": {"state": "done",
                                       "text": f"共 {len(entries)} 项"}}})
        await ctx.emit(ops)


# ---------------------------------------------------------------- 模板 2：文本摘要（模型参与）

SLOTS = ("points", "conclusion", "risks")
SLOT_LABELS = {"points": "要点", "conclusion": "一句话结论", "risks": "风险提示"}


class TextSummary(Template):
    """文本摘要 —— 模型把固定文本折叠成三个 slot，服务端映射成组件流。"""

    id = "text_summary"
    title = "文本摘要"
    needs_model = True

    DEFAULT_TEXT = (
        "清灶是一个本机后台任务料理台：每个长任务是一锅，tab 即锅，实时看到火候。"
        "关键动作弹出原生审批卡，确认后才动手。host server 负责 session 管理、"
        "模板剧本与 patch 生产；App 端只用 SwiftUI 原生组件渲染组件流，初始帧之后"
        "只收增量 patch。")

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": "文本摘要", "level": 2}},
            {"type": "progress", "id": "pg", "props": {"value": -1,
                                                       "label": "模型思考中"}},
            {"type": "section", "id": "sec_points",
             "props": {"title": "要点"},
             "children": [_skeleton("skel_points", 2)]},
            {"type": "section", "id": "sec_conclusion",
             "props": {"title": "一句话结论"},
             "children": [_skeleton("skel_conclusion", 1)]},
            {"type": "section", "id": "sec_risks",
             "props": {"title": "风险提示"},
             "children": [_skeleton("skel_risks", 1)]},
        ])

    async def run(self, ctx: Ctx, params: dict) -> None:
        text = params.get("text") or self.DEFAULT_TEXT
        prompt = (
            "把下面的文本压缩成 JSON，格式："
            '{"points": ["...", "..."], "conclusion": "一句话", "risks": ["..."]}'
            "。points 2-4 条，risks 0-2 条，全部用中文。只输出 JSON。\n\n" + text)
        await ctx.emit([
            {"op": "replace", "target": "pg",
             "node": {"type": "progress", "id": "pg",
                      "props": {"value": 0.5, "label": "模型生成中"}}}])

        # ---- M49 流式渐进：每个 delta 重扫截断 JSON，元素完成边界即出 patch
        # points 逐条出现、conclusion 打字机式生长——服务端不等完整响应。
        # 流尽后再走一次性 extract_json 终局纠偏（与旧版语义一致），
        # 非 JSON 输出时旧降级路径不变（原文进结论区）。
        shown: dict[str, Any] = {}   # 已 emit 的槽值（渐进 diff 的基线）
        pg_value = 0.5
        raw = ""
        async for delta in ctx.model.chat_stream(
                [{"role": "user", "content": prompt}], max_tokens=400):
            raw += delta
            slots = extract_stream_slots(raw)
            ops = _stream_diff_ops(shown, slots)
            if not ops:
                continue
            # 槽每出现一个，进度往前挪一点（到不了 1.0——终局给）
            progressed = 0.5 + 0.15 * sum(1 for k in SLOTS if k in shown)
            if progressed > pg_value:
                pg_value = progressed
                ops.append({"op": "replace", "target": "pg",
                            "node": {"type": "progress", "id": "pg",
                                     "props": {"value": round(pg_value, 2),
                                               "label": "流式生成中"}}})
            await ctx.emit(ops)

        # ---- 终局：一次性解析纠偏 + 补空槽「（无）」+ pg 完成
        data = extract_json(raw)
        ops: list[dict] = []
        if not isinstance(data, dict):
            # 降级：原文装进结论区，不断流
            data = {"points": [], "conclusion": raw.strip()[:500],
                    "risks": []}
        for slot in SLOTS:
            if not (shown.get(slot) or []):
                ops.append({"op": "remove", "target": f"skel_{slot}"})
            val = data.get(slot)
            want: list[str]
            if isinstance(val, list) and val:
                want = [str(x) for x in val[:4]]
            elif isinstance(val, str) and val:
                want = [val]
            else:
                want = ["（无）"]
            have = [str(x) for x in shown.get(slot) or []]
            # 流式没提取到 / 提取少了：补齐；内容不同的条目 replace 纠偏
            for i, w in enumerate(want):
                if i >= len(have):
                    ops.append({"op": "add", "parent": f"sec_{slot}",
                                "index": i,
                                "node": {"type": "text",
                                          "id": f"txt_{slot}_{i}",
                                          "props": {
                                              "text": w,
                                              "style": "body"
                                              if want[0] != "（无）"
                                              else "caption"}}})
                elif have[i] != w:
                    ops.append({"op": "replace", "target": f"txt_{slot}_{i}",
                                "node": {"type": "text",
                                          "id": f"txt_{slot}_{i}",
                                          "props": {"text": w, "style": "body"}}})
        ops.append({"op": "replace", "target": "pg",
                    "node": {"type": "progress", "id": "pg",
                             "props": {"value": 1.0, "label": "完成"}}})
        await ctx.emit(ops)


def _stream_diff_ops(shown: dict, slots: dict) -> list[dict]:
    """流式增量：把 slots 相对 shown 的新内容变成 ops（无新内容返回空）。

    shown 在调用方于 emit 后同步更新。list 槽只增（元素只在引号闭合
    时产出，不会回缩）；str 槽（conclusion）打字机式 replace——第一次
    add（同时清掉该槽的 skeleton）。
    """
    ops: list[dict] = []
    for slot in ("points", "risks"):
        cur = slots.get(slot) or []
        have = shown.get(slot) or []
        for i in range(len(have), len(cur)):
            if not have and i == 0:
                ops.append({"op": "remove", "target": f"skel_{slot}"})
            ops.append({"op": "add", "parent": f"sec_{slot}", "index": i,
                        "node": {"type": "text", "id": f"txt_{slot}_{i}",
                                 "props": {"text": str(cur[i]),
                                           "style": "body"}}})
    c = slots.get("conclusion")
    if c:
        if "conclusion" in shown:
            if c != shown["conclusion"]:
                ops.append({"op": "replace", "target": "txt_conclusion_0",
                            "node": {"type": "text", "id": "txt_conclusion_0",
                                     "props": {"text": c, "style": "body"}}})
        else:
            ops.append({"op": "remove", "target": "skel_conclusion"})
            ops.append({"op": "add", "parent": "sec_conclusion", "index": 0,
                        "node": {"type": "text", "id": "txt_conclusion_0",
                                 "props": {"text": c, "style": "body"}}})
    if ops:
        shown.update(slots)   # 键单调增长（buffer 前缀兼容），保留旧的
    return ops


# ---------------------------------------------------------------- 模板 3：模型问答压测（模型循环调用）


class ModelQA(Template):
    """模型问答压测 —— n 个固定问题循环打模型，逐题出结果。"""

    id = "model_qa"
    title = "模型问答压测"
    needs_model = True

    QUESTIONS = [
        "什么是 WebSocket？一句话。",
        "什么是 JSON Patch？一句话。",
        "什么是 idempotent？一句话。",
        "什么是尾延迟 p95？一句话。",
        "什么是 4-bit 量化？一句话。",
        "什么是 KV cache？一句话。",
    ]

    def initial_tree(self, params: dict) -> dict:
        n = int(params.get("n", 3))
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": f"模型问答压测 · {n} 题", "level": 2}},
            {"type": "progress", "id": "pg",
             "props": {"value": 0.0, "label": "0/" + str(n)}},
            {"type": "column", "id": "qa_list", "props": {},
             "children": [
                 {"type": "section", "id": f"q_{i}",
                  "props": {"title": self.QUESTIONS[i % len(self.QUESTIONS)]},
                  "children": [_skeleton(f"skel_q_{i}", 1)]}
                 for i in range(n)]},
            {"type": "row", "id": "actions", "props": {"gap": 8},
             "children": [
                 {"type": "button", "id": "btn_stop",
                  "props": {"label": "停止", "style": "secondary",
                            "event": "cancel"}}]},
        ])

    def __init__(self):
        self._stopped = asyncio.Event()

    async def run(self, ctx: Ctx, params: dict) -> None:
        n = int(params.get("n", 3))
        for i in range(n):
            if self._stopped.is_set():
                break
            q = self.QUESTIONS[i % len(self.QUESTIONS)]
            # M50：骨架先行换「生成中」行（badge 打字机反馈），流式
            # delta 渐进 replace 文本；停止键在 delta 粒度打断当前题
            # （不等整题生成完）——题与题之间也照旧检查。
            await ctx.emit([
                {"op": "remove", "target": f"skel_q_{i}"},
                {"op": "add", "parent": f"q_{i}", "index": 0,
                 "node": {"type": "row", "id": f"arow_{i}",
                          "props": {"gap": 6},
                          "children": [
                              {"type": "badge", "id": f"abadge_{i}",
                               "props": {"text": "生成中", "tone": "info"}},
                              {"type": "text", "id": f"atxt_{i}",
                               "props": {"text": "", "style": "caption"}}]}}])
            raw = ""
            shown = ""
            ok = True
            stopped_mid = False
            try:
                async for delta in ctx.model.chat_stream(
                        [{"role": "user", "content": q + " 只回答一句话。"}],
                        max_tokens=120):
                    if self._stopped.is_set():
                        stopped_mid = True
                        break        # delta 粒度打断，不再吃后续 token
                    raw += delta
                    # 答案口径与旧版一致：模型可能多行，取最后一行
                    text = raw.strip().splitlines()
                    text = text[-1] if text else ""
                    if text and text != shown:
                        shown = text
                        await ctx.emit([
                            {"op": "replace", "target": f"atxt_{i}",
                             "node": {"type": "text", "id": f"atxt_{i}",
                                      "props": {"text": shown[:200],
                                                "style": "caption"}}}])
            except Exception:  # noqa: BLE001 —— 单题失败不断流
                raw, ok = "（模型调用失败）", False
            lines = raw.strip().splitlines()
            answer = shown or (lines[-1] if lines else "（空）")
            if not ok:
                answer = "（模型调用失败）"
            await ctx.emit([
                {"op": "replace", "target": f"atxt_{i}",
                 "node": {"type": "text", "id": f"atxt_{i}",
                          "props": {"text": answer[:200],
                                    "style": "caption"}}},
                {"op": "replace", "target": f"abadge_{i}",
                 "node": {"type": "badge", "id": f"abadge_{i}",
                          "props": {
                              "text": "已停" if stopped_mid
                              else ("OK" if ok else "ERR"),
                              "tone": "info" if stopped_mid
                              else ("ok" if ok else "error")}}},
                {"op": "replace", "target": "pg",
                 "node": {"type": "progress", "id": "pg",
                          "props": {"value": (i + 1) / n,
                                    "label": f"{i + 1}/{n}"}}}])

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        if msg.get("node_id") == "btn_stop" and msg.get("event") == "tap":
            self._stopped.set()
            return [{"op": "replace", "target": "btn_stop",
                     "node": {"type": "status", "id": "btn_stop",
                              "props": {"state": "idle", "text": "已停止"}}}]
        return []


# ---------------------------------------------------------------- 模板 4：清灶审批（L0-L3 全链路）


class CleanSweep(Template):
    """清灶审批 —— 审批分级全链路，本地确定性剧本（不碰模型）：

    - L0 只读（刷新计数）：自动放行，不出卡；
    - L1 记住：tg_remember 打开后，本会话内的单项删除不再出卡；
    - L2 每次确认：单项删除出卡，confirm 才动手；
    - L3 双确认：全部清灶要点两次 confirm。
    确认后的「删除」用 move op 把行从「灶台上」挪进「已清」区——
    id 稳定的交互重排，不是整树重排。
    """

    id = "clean_sweep"
    title = "清灶审批"
    needs_model = False

    def __init__(self):
        self._names: list[str] = []
        self._trash: set[int] = set()      # 已挪进「已清」区的行号
        self._remember = False        # L1
        self._pending: int | None = None   # L2 待确认的行号
        self._ap_all = 0              # L3 阶段：0 无卡，1 待二次确认

    def initial_tree(self, params: dict) -> dict:
        path = params.get("path", "proto")
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": f"清灶审批 · {path}", "level": 2}},
            {"type": "status", "id": "st",
             "props": {"state": "active", "text": "扫描中…"}},
            {"type": "column", "id": "ap_slot", "props": {},
             "children": []},   # 审批卡在这里插入/移除，不动其他子树
            {"type": "toggle", "id": "tg_remember",
             "props": {"label": "L1：本会话记住删除选择", "value": False,
                       "event": "toggle"}},
            {"type": "section", "id": "sec_keep", "props": {"title": "灶台上"},
             "children": [_skeleton("skel_k", 2)]},
            {"type": "section", "id": "sec_trash", "props": {"title": "已清"},
             "children": []},
            {"type": "row", "id": "actions", "props": {"gap": 8},
             "children": [
                 {"type": "button", "id": "btn_refresh",
                  "props": {"label": "L0 刷新计数", "style": "secondary",
                            "event": "tap"}},
                 {"type": "button", "id": "btn_all",
                  "props": {"label": "L3 全部清灶", "style": "primary",
                            "event": "tap"}}]},
        ])

    async def run(self, ctx: Ctx, params: dict) -> None:
        path = os.path.expanduser(params.get("path", "proto"))
        try:
            self._names = sorted(os.listdir(path))[:8]
        except OSError as e:
            await ctx.emit([
                {"op": "replace", "target": "st",
                 "node": {"type": "status", "id": "st",
                          "props": {"state": "error", "text": str(e)}}}])
            return
        ops: list[dict] = [{"op": "remove", "target": "skel_k"}]
        for i, name in enumerate(self._names):
            ops.append({"op": "add", "parent": "sec_keep", "index": i,
                        "node": {"type": "row", "id": f"row_{i:02d}",
                                 "props": {"gap": 8},
                                 "children": [
                                     {"type": "text", "id": f"k_{i:02d}",
                                      "props": {"text": name, "style": "body"}},
                                     {"type": "button", "id": f"btn_{i:02d}",
                                      "props": {"label": "清",
                                                "style": "secondary",
                                                "event": "tap"}}]}})
        ops.append({"op": "replace", "target": "st",
                    "node": {"type": "status", "id": "st",
                             "props": self._st_props()}})
        await ctx.emit(ops)

    # ------------------------------------------------ 状态与交互

    def _st_props(self) -> dict:
        return {"state": "done",
                "text": f"灶台上 {len(self._names) - len(self._trash)}"
                        f" 项 · 已清 {len(self._trash)} 项"}

    def _status_op(self) -> dict:
        return {"op": "replace", "target": "st",
                "node": {"type": "status", "id": "st",
                         "props": self._st_props()}}

    def _ap_card(self, level: str, title: str, detail: str,
                 confirm_label: str) -> dict:
        return {"op": "add", "parent": "ap_slot", "index": 0,
                "node": {"type": "approval", "id": "ap",
                         "props": {"level": level, "title": title,
                                   "detail": detail,
                                   "confirm_label": confirm_label,
                                   "cancel_label": "取消",
                                   "expiry": 0}}}

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        node, event = msg.get("node_id"), msg.get("event")
        if node == "tg_remember" and event == "toggle":
            self._remember = bool(msg.get("value"))
            return []
        if node == "btn_refresh":   # L0：只读操作自动放行
            return [self._status_op()]
        if node == "btn_all":       # L3：出卡求双确认
            if self._ap_all == 0:
                self._ap_all = 1
                return [self._ap_card(
                    "L3", "全部清灶",
                    "L3 双确认 · 第一步：点「确认」进入最终确认。",
                    "确认")]
            return []
        if node == "ap" and event == "cancel":
            self._pending, self._ap_all = None, 0
            return [{"op": "remove", "target": "ap"}]
        if node == "ap" and event == "confirm":
            if self._ap_all == 1:   # L3 第一次确认：换卡，等第二次
                self._ap_all = 2
                return [{"op": "replace", "target": "ap",
                         "node": {"type": "approval", "id": "ap",
                                  "props": {"level": "L3", "title": "全部清灶",
                                            "detail": "L3 双确认 · 第二步："
                                            "再点一次「确认执行」才会清。",
                                            "confirm_label": "确认执行",
                                            "cancel_label": "取消",
                                            "expiry": 0}}}]
            if self._ap_all == 2:   # L3 第二次确认：全清
                ops: list[dict] = [{"op": "remove", "target": "ap"}]
                for i in range(len(self._names)):
                    if i not in self._trash:
                        ops.append({"op": "move", "target": f"row_{i:02d}",
                                    "parent": "sec_trash", "index": 0})
                        self._trash.add(i)
                ops.append(self._status_op())
                self._ap_all = 0
                return ops
            if self._pending is not None:   # L2 确认：单项入已清
                i = self._pending
                self._pending = None
                self._trash.add(i)
                return [{"op": "remove", "target": "ap"},
                        {"op": "move", "target": f"row_{i:02d}",
                         "parent": "sec_trash", "index": 0},
                        self._status_op()]
            return []
        if node.startswith("btn_") and event == "tap":
            if self._remember:      # L1：本会话已记住，直接放行
                i = int(node[4:])
                if i in self._trash:
                    return []
                self._trash.add(i)
                return [{"op": "move", "target": f"row_{i:02d}",
                         "parent": "sec_trash", "index": 0},
                        self._status_op()]
            # L2：每次确认
            i = int(node[4:])
            if i in self._trash:
                return []
            self._pending = i
            return [self._ap_card(
                "L2", f"删除 {self._names[i]}",
                "L2 每次确认：删除会把该项挪进「已清」区（move op，id 不变）。",
                "确认删除")]
        return []


# ---------------------------------------------------------------- 模板 5：Token 账本（模型调用流水进 UI）

LEDGER_ROWS = (
    ("calls", "调用", "info", "次"),
    ("prompt_tokens", "prompt", "info", "tok"),
    ("completion_tokens", "completion", "info", "tok"),
    ("total_tokens", "总 tokens", "ok", "tok"),
    ("ttft_med", "TTFT 中位", "warn", "ms"),
    ("errors", "错误", "error", "次"),
    # M56 模型链路可观测：多端点切换/回切/健康探针计数进账本
    ("active_endpoint", "当前端点", "info", ""),
    ("failovers", "故障切换", "warn", "次"),
    ("fallbacks", "回切试探", "info", "次"),
    ("probe_ok", "健康探活", "info", "次"),
)


class Ledger(Template):
    """Token 账本 —— ModelClient 全局调用流水接进 UI。

    行在 initial 全量声明（label 常量 + value 占位 "--"），run/刷新只
    replace value 文本：零 add/remove，天然过重排门。
    """

    id = "ledger"
    title = "Token 账本"
    needs_model = False

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": "Token 账本 · 模型调用流水", "level": 2}},
            {"type": "status", "id": "st",
             "props": {"state": "active", "text": "读取中…"}},
            {"type": "column", "id": "rows", "props": {},
             "children": [
                 {"type": "row", "id": f"row_{key}", "props": {"gap": 8},
                  "children": [
                      {"type": "badge", "id": f"b_{key}",
                       "props": {"text": label, "tone": tone}},
                      {"type": "text", "id": f"tv_{key}",
                       "props": {"text": "--", "style": "body"}},
                  ]}
                 for key, label, tone, _unit in LEDGER_ROWS]},
            {"type": "button", "id": "btn_refresh",
             "props": {"label": "刷新账本", "style": "secondary",
                       "event": "tap"}},
        ])

    def _values(self, model) -> dict[str, str]:
        s = getattr(model, "stats", {}) or {}
        ttfts = sorted(s.get("ttfts") or [])
        med = ttfts[len(ttfts) // 2] if ttfts else float("nan")
        total = s.get("prompt_tokens", 0) + s.get("completion_tokens", 0)
        return {
            "calls": f"{s.get('calls', 0)} 次",
            "prompt_tokens": f"{s.get('prompt_tokens', 0):,} tok",
            "completion_tokens": f"{s.get('completion_tokens', 0):,} tok",
            "total_tokens": f"{total:,} tok",
            "ttft_med": f"{med * 1000:.0f} ms" if ttfts else "—",
            "errors": f"{s.get('errors', 0)} 次",
            "active_endpoint": str(s.get("active_endpoint", "1/1")),
            "failovers": f"{s.get('failovers', 0)} 次",
            "fallbacks": f"{s.get('fallbacks', 0)} 次",
            "probe_ok": f"{s.get('probe_ok', 0)} 次",
        }

    def _ops(self, model, state: str, note: str) -> list[dict]:
        vals = self._values(model)
        ops = [{"op": "replace", "target": f"tv_{key}",
                "node": {"type": "text", "id": f"tv_{key}",
                         "props": {"text": val, "style": "body"}}}
               for key, val in vals.items()]
        ops.append({"op": "replace", "target": "st",
                    "node": {"type": "status", "id": "st",
                             "props": {"state": state, "text": note}}})
        return ops

    async def run(self, ctx: Ctx, params: dict) -> None:
        await ctx.emit(self._ops(ctx.model, "done", "账本已就绪"))

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        if msg.get("node_id") == "btn_refresh" and msg.get("event") == "tap":
            return self._ops(ctx.model, "done", "账本已刷新")
        return []


# ---------------------------------------------------------------- 模板 6：控制面板（交互控件全回路，M61）


class ControlPanel(Template):
    """控制面板 —— toggle/slider/select/text_field/button 五类控件
    交互全回路（本地确定性，不碰模型）。

    M61 之前 App 端 select 是死控件（Picker .constant 永不回发）、
    text_field 提交不带 value，server 端也没有模板应答这两类交互。
    本模板是全回路的 server 半边：每次交互应答 frame.patch——
    控件节点值 replace（权威回显）+ 回显 status 行更新。
    """

    id = "control_panel"
    title = "控制面板"
    needs_model = False

    MODES = ["低", "中", "高"]

    def __init__(self):
        self._power = False
        self._vol = 30.0
        self._mode = "中"
        self._note = ""
        self._committed = False

    def _echo(self) -> str:
        return (f"电源={'开' if self._power else '关'} · "
                f"音量={self._vol:.0f} · 档位={self._mode} · "
                f"备注={self._note or '（空）'}")

    def _ctl_node(self, nid: str) -> dict:
        if nid == "tg_power":
            return {"type": "toggle", "id": nid,
                    "props": {"label": "电源", "value": self._power,
                              "event": "toggle"}}
        if nid == "sl_vol":
            return {"type": "slider", "id": nid,
                    "props": {"label": "音量", "value": self._vol,
                              "min": 0, "max": 100, "event": "change"}}
        if nid == "sel_mode":
            return {"type": "select", "id": nid,
                    "props": {"label": "档位", "value": self._mode,
                              "options": self.MODES, "event": "change"}}
        # tf_note：server 权威值回写（App 端本地草稿不依赖它）
        return {"type": "text_field", "id": nid,
                "props": {"label": "备注", "placeholder": "输入后回车提交",
                          "value": self._note[:200]}}

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": "控制面板 · 控件全回路", "level": 2}},
            {"type": "status", "id": "st_echo",
             "props": {"state": "active", "text": self._echo()}},
            self._ctl_node("tg_power"),
            self._ctl_node("sl_vol"),
            self._ctl_node("sel_mode"),
            self._ctl_node("tf_note"),
            {"type": "button", "id": "btn_commit",
             "props": {"label": "提交", "style": "primary", "event": "tap"}},
        ])

    async def run(self, ctx: Ctx, params: dict) -> None:
        # 控件全在 initial 就绪；run 只把回显行从 active 转 done
        await ctx.emit([
            {"op": "replace", "target": "st_echo",
             "node": {"type": "status", "id": "st_echo",
                      "props": {"state": "done", "text": self._echo()}}}])

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        node, event = msg.get("node_id"), msg.get("event")
        v = msg.get("value")
        if node == "tg_power" and event == "toggle":
            self._power = bool(v)
        elif node == "sl_vol" and event == "change":
            try:
                self._vol = max(0.0, min(100.0, float(v)))
            except (TypeError, ValueError):
                return []
        elif node == "sel_mode" and event == "change":
            if str(v) not in self.MODES:
                return []
            self._mode = str(v)
        elif node == "tf_note" and event == "submit":
            self._note = (str(v) if v is not None else "")[:200]
        elif node == "btn_commit" and event == "tap":
            self._committed = True
        else:
            return []
        ops: list[dict] = []
        if node != "btn_commit":
            ops.append({"op": "replace", "target": node,
                        "node": self._ctl_node(node)})
        prefix = "已提交 · " if self._committed else ""
        # state 合法值只有 idle|active|done|error——提交成功用「已提交」
        # 前缀承载，state 保持 done
        ops.append({"op": "replace", "target": "st_echo",
                    "node": {"type": "status", "id": "st_echo",
                             "props": {"state": "done",
                                       "text": prefix + self._echo()}}})
        return ops


# ---------------------------------------------------------------- 模板 7：组件画廊（词汇全覆盖，M62）


class ComponentGallery(Template):
    """组件画廊 —— grid/list/image/divider/container 五类组件词汇
    端到端全覆盖（本地确定性，不碰模型）。

    M62 盘点：这五类 proto 白名单齐、App 渲染分支齐，但此前零模板
    产出——渲染分支是死代码，从未被任何探针走到。本模板在 run()
    里用 PIL 生成确定性 PNG（左 2/3 炉火橙 + 炭黑条纹 + 白竖线，
    供 App 端 AsyncImage 像素判据），再把五类组件 patch 进
    container（增量路径，不走 initial 整树）。
    """

    id = "component_gallery"
    title = "组件画廊"
    needs_model = False

    PNG_PATH = "/tmp/a2ui_gallery.png"

    def _make_png(self) -> None:
        from PIL import Image, ImageDraw   # 局部 import：无 PIL 环境不拖累启动

        w, h = 600, 200
        img = Image.new("RGB", (w, h), (0x14, 0x12, 0x0F))   # 炭黑底
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, w * 2 // 3, h], fill=(0xE8, 0x84, 0x2C))  # 炉火橙
        d.rectangle([w * 2 // 3 + 20, 20, w * 2 // 3 + 60, h - 20],
                    fill=(0xF2, 0xEB, 0xDD))   # 白竖线（像素判据第二锚）
        img.save(self.PNG_PATH)

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [
            {"type": "heading", "id": "hd",
             "props": {"text": "组件画廊 · 词汇全覆盖", "level": 2}},
            {"type": "status", "id": "st",
             "props": {"state": "active", "text": "素材生成中…"}},
            _skeleton("skel_g", 2),
            {"type": "container", "id": "wrap", "props": {"gap": 12},
             "children": []},
        ])

    async def run(self, ctx: Ctx, params: dict) -> None:
        self._make_png()
        # M66：重 grid 口径（n 徽章 + n 行）。坏值回落默认 6，open 不炸锅
        try:
            n = max(1, int(params.get("n", 6)))
        except (TypeError, ValueError):
            n = 6
        tones = ("info", "ok", "warn")
        await ctx.emit([
            {"op": "remove", "target": "skel_g"},
            {"op": "add", "parent": "wrap", "index": 0,
             "node": {"type": "grid", "id": "gr", "props": {"cols": 3},
                      "children": [
                          {"type": "badge", "id": f"gb_{i}",
                           "props": {"text": f"项 {i}", "tone": tones[i % 3]}}
                          for i in range(n)]}},
            {"op": "add", "parent": "wrap", "index": 1,
             "node": {"type": "list", "id": "ls",
                      "props": {"title": "覆盖清单"},
                      "children": [
                          {"type": "text", "id": f"lt_{i}",
                           "props": {"text": f"清单第 {i} 行", "style": "body"}}
                          for i in range(n)]}},
            {"op": "add", "parent": "wrap", "index": 2,
             "node": {"type": "divider", "id": "dv", "props": {}}},
            {"op": "add", "parent": "wrap", "index": 3,
             "node": {"type": "image", "id": "img",
                      "props": {"src": f"file://{self.PNG_PATH}",
                                 "alt": "覆盖测试图"}}},
            {"op": "replace", "target": "st",
             "node": {"type": "status", "id": "st",
                      "props": {"state": "done",
                                 "text": f"五类组件已就位 · n={n}"}}}])


# ---------------------------------------------------------------- 模板 8：深嵌套（M71）


class DeepNest(Template):
    """深嵌套渲染门槛——proto M69 限深 MAX_DEPTH=32，限内的合法
    深树（嵌套 column 每层一个 text 行）的 App 渲染从未实测：
    NodeView 递归 32 层 SwiftUI 嵌套是契约内行为，量它。

    M77：尾部交互行（button/toggle/select，M73 同款模式）——
    深树（NodeView 递归 32 层）上交互回写引发整树 re-render 的
    开销从未量化。交互不碰嵌套链（只 replace 控件与状态行），
    M71/M76 判据口径不变。"""

    id = "deep_nest"
    title = "深嵌套"
    needs_model = False

    STEPS = ["浅", "中", "深"]

    def __init__(self):
        self._taps = 0
        self._fold = False
        self._step = "中"

    def _st_text(self) -> str:
        return (f"交互 {self._taps} 次 · 档位 {self._step} · "
                f"折叠 {'开' if self._fold else '关'}")

    def _ctl_node(self, nid: str) -> dict:
        if nid == "btn_tick":
            return {"type": "button", "id": nid,
                    "props": {"label": "计数", "style": "primary",
                              "event": "tap"}}
        if nid == "tg_fold":
            return {"type": "toggle", "id": nid,
                    "props": {"label": "折叠", "value": self._fold,
                              "event": "toggle"}}
        return {"type": "select", "id": nid,
                "props": {"label": "档位", "value": self._step,
                          "options": self.STEPS, "event": "change"}}

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [_skeleton("skel_d", lines=2),
                             {"type": "status", "id": "st_nest",
                              "props": {"state": "active",
                                        "text": "深嵌套生成中…"}}])

    async def run(self, ctx: Ctx, params: dict) -> None:
        try:
            depth = max(1, min(int(params.get("depth", 32)), 32))
        except (TypeError, ValueError):
            depth = 32
        # 每层一个 text 行 + 下一层（叶子层只有 text）——有内容可断言
        node = {"type": "text", "id": "leaf",
                "props": {"text": "最底层到此为止"}}
        for i in range(depth - 1, -1, -1):
            node = _col(f"nest_{i}", [
                {"type": "text", "id": f"row_{i}",
                 "props": {"text": f"层级 {i}"}},
                node])
        await ctx.emit([
            {"op": "remove", "target": "skel_d"},
            {"op": "add", "parent": "root", "index": 0, "node": node},
            # M77 交互行：嵌套链之后、状态行之前（树深仍 33）
            {"op": "add", "parent": "root", "index": 1,
             "node": _col("di_row", [self._ctl_node("btn_tick"),
                                     self._ctl_node("tg_fold"),
                                     self._ctl_node("sel_gear")])},
            {"op": "replace", "target": "st_nest",
             "node": {"type": "status", "id": "st_nest",
                      "props": {"state": "done",
                                "text": f"深嵌套 {depth} 层就绪"}}}])

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        node, event = msg.get("node_id"), msg.get("event")
        v = msg.get("value")
        if node == "btn_tick" and event == "tap":
            self._taps += 1
        elif node == "tg_fold" and event == "toggle":
            self._fold = bool(v)
        elif node == "sel_gear" and event == "change":
            if str(v) not in self.STEPS:
                return []
            self._step = str(v)
        else:
            return []
        ops: list[dict] = []
        if node != "btn_tick":   # button 无权威值，只回状态行
            ops.append({"op": "replace", "target": node,
                        "node": self._ctl_node(node)})
        ops.append({"op": "replace", "target": "st_nest",
                    "node": {"type": "status", "id": "st_nest",
                             "props": {"state": "done",
                                       "text": self._st_text()}}})
        return ops


# ---------------------------------------------------------------- 模板 9：嵌套矩阵（M72）


class GridMatrix(Template):
    """grid in grid 嵌套重渲染门槛——App 的 gridView 是非 lazy
    VStack/HStack + ForEach 全量建视图，child 经 NodeView 递归；
    嵌套 grid（grid 的孩子是含 grid 的容器）= 渲染树组合爆炸的
    真实风险面，从未量化（gallery 是平铺 grid+list，DeepNest 是
    窄链深）。外层 grid n 个 cell，每 cell = 小 column（标签 +
    3×3 小 grid 徽章）——宽 × 嵌套双轴同时压。

    M73：尾部交互行（button/toggle/select）——重树下交互回写：
    每次 patch 应用引发整树（1000+ 节点）re-render，与静态渲染
    不同的真实用户操作轴。交互不碰大 grid 结构（只 replace 控件
    与状态行），M72 判据口径不变。"""

    id = "grid_matrix"
    title = "嵌套矩阵"
    needs_model = False

    STEPS = ["轻", "中", "重"]

    def __init__(self):
        self._taps = 0
        self._run = False
        self._step = "中"

    def _st_text(self) -> str:
        return (f"交互 {self._taps} 次 · 档位 {self._step} · "
                f"刷新 {'开' if self._run else '关'}")

    def _ctl_node(self, nid: str) -> dict:
        if nid == "btn_bump":
            return {"type": "button", "id": nid,
                    "props": {"label": "加一块", "style": "primary",
                              "event": "tap"}}
        if nid == "tg_run":
            return {"type": "toggle", "id": nid,
                    "props": {"label": "持续刷新", "value": self._run,
                              "event": "toggle"}}
        return {"type": "select", "id": nid,
                "props": {"label": "档位", "value": self._step,
                          "options": self.STEPS, "event": "change"}}

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [_skeleton("skel_m", lines=2),
                             {"type": "status", "id": "st_m",
                              "props": {"state": "active",
                                        "text": "嵌套矩阵生成中…"}}])

    async def run(self, ctx: Ctx, params: dict) -> None:
        try:
            n = max(1, int(params.get("n", 20)))
        except (TypeError, ValueError):
            n = 20
        tones = ("info", "ok", "warn")
        cells = [
            _col(f"cell_{i}", [
                {"type": "text", "id": f"cl_{i}",
                 "props": {"text": f"块 {i}", "style": "body"}},
                {"type": "grid", "id": f"ig_{i}", "props": {"cols": 3},
                 "children": [
                     {"type": "badge", "id": f"ib_{i}_{j}",
                      "props": {"text": f"{i}.{j}", "tone": tones[j % 3]}}
                     for j in range(9)]}])
            for i in range(n)]
        await ctx.emit([
            {"op": "remove", "target": "skel_m"},
            {"op": "add", "parent": "root", "index": 0,
             "node": {"type": "grid", "id": "gm", "props": {"cols": 2},
                      "children": cells}},
            # M73 交互行：bm 大 grid 之后、状态行之前（树深仍 4）
            {"op": "add", "parent": "root", "index": 1,
             "node": _col("it_row", [self._ctl_node("btn_bump"),
                                     self._ctl_node("tg_run"),
                                     self._ctl_node("sel_step")])},
            {"op": "replace", "target": "st_m",
             "node": {"type": "status", "id": "st_m",
                      "props": {"state": "done",
                                "text": f"嵌套矩阵 {n} 块就绪"}}}])

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        node, event = msg.get("node_id"), msg.get("event")
        v = msg.get("value")
        if node == "btn_bump" and event == "tap":
            self._taps += 1
        elif node == "tg_run" and event == "toggle":
            self._run = bool(v)
        elif node == "sel_step" and event == "change":
            if str(v) not in self.STEPS:
                return []
            self._step = str(v)
        else:
            return []
        ops: list[dict] = []
        if node != "btn_bump":   # button 无权威值，只回状态行
            ops.append({"op": "replace", "target": node,
                        "node": self._ctl_node(node)})
        ops.append({"op": "replace", "target": "st_m",
                    "node": {"type": "status", "id": "st_m",
                             "props": {"state": "done",
                                       "text": self._st_text()}}})
        return ops


# ---------------------------------------------------------------- 模板 10：深链矩阵（M87）


class MatrixNest(Template):
    """深链矩阵渲染门槛——宽 × 深组合爆炸的最后形态。

    M71 验的是纯深链（deep_nest 32 层窄链）、M72 验的是宽嵌套
    （grid_matrix cell 内 3×3 小 grid，树深 4）——宽 grid × 每 cell
    深链的组合从未验：非 lazy ForEach 建 n 个 cell、每个 cell 的
    NodeView 递归 d 层，两种渲染爆炸的乘积。n=20 cell × d=29 链深
    （总树深 31，贴 proto MAX_DEPTH=32 上限内）→ 1187 节点。

    交互行（GridMatrix 同款）：宽深组合树上交互回写。"""

    id = "matrix_nest"
    title = "深链矩阵"
    needs_model = False

    STEPS = ["轻", "中", "重"]

    def __init__(self):
        self._taps = 0
        self._run = False
        self._step = "中"

    def _st_text(self) -> str:
        return (f"交互 {self._taps} 次 · 档位 {self._step} · "
                f"刷新 {'开' if self._run else '关'}")

    def _ctl_node(self, nid: str) -> dict:
        if nid == "btn_bump":
            return {"type": "button", "id": nid,
                    "props": {"label": "加一链", "style": "primary",
                              "event": "tap"}}
        if nid == "tg_run":
            return {"type": "toggle", "id": nid,
                    "props": {"label": "持续刷新", "value": self._run,
                              "event": "toggle"}}
        return {"type": "select", "id": nid,
                "props": {"label": "档位", "value": self._step,
                          "options": self.STEPS, "event": "change"}}

    def initial_tree(self, params: dict) -> dict:
        return _col("root", [_skeleton("skel_nm", lines=2),
                             {"type": "status", "id": "st_nm",
                              "props": {"state": "active",
                                        "text": "深链矩阵生成中…"}}])

    async def run(self, ctx: Ctx, params: dict) -> None:
        try:
            n = max(1, min(int(params.get("n", 20)), 100))
        except (TypeError, ValueError):
            n = 20
        # 链深上界：总深 = root(0) + gm(1) + 链顶容器(2) + d 层 + 叶 badge
        # = 2 + d，贴 MAX_DEPTH=32 内 → d ≤ 29（cell 即链顶，无独立容器层）
        try:
            d = max(1, min(int(params.get("d", 29)), 29))
        except (TypeError, ValueError):
            d = 28
        cells = []
        for i in range(n):
            # 链尾 badge（有内容可断言），自底向上套 d 层 column（每层一行 text）
            node = {"type": "badge", "id": f"nb_{i}",
                    "props": {"text": f"{i} 链底", "tone": "info"}}
            for j in range(d - 1, -1, -1):
                node = _col(f"nc_{i}_{j}", [
                    {"type": "text", "id": f"nl_{i}_{j}",
                     "props": {"text": f"链 {i} 层 {j}", "style": "body"}},
                    node])
            cells.append(node)
        await ctx.emit([
            {"op": "remove", "target": "skel_nm"},
            {"op": "add", "parent": "root", "index": 0,
             "node": {"type": "grid", "id": "gm", "props": {"cols": 2},
                      "children": cells}},
            {"op": "add", "parent": "root", "index": 1,
             "node": _col("it_row", [self._ctl_node("btn_bump"),
                                     self._ctl_node("tg_run"),
                                     self._ctl_node("sel_step")])},
            {"op": "replace", "target": "st_nm",
             "node": {"type": "status", "id": "st_nm",
                      "props": {"state": "done",
                                "text": f"深链矩阵 {n} 链 × {d} 层就绪"}}}])

    def on_interaction(self, ctx: Ctx, msg: dict) -> list[dict]:
        node, event = msg.get("node_id"), msg.get("event")
        v = msg.get("value")
        if node == "btn_bump" and event == "tap":
            self._taps += 1
        elif node == "tg_run" and event == "toggle":
            self._run = bool(v)
        elif node == "sel_step" and event == "change":
            if str(v) not in self.STEPS:
                return []
            self._step = str(v)
        else:
            return []
        ops: list[dict] = []
        if node != "btn_bump":   # button 无权威值，只回状态行
            ops.append({"op": "replace", "target": node,
                        "node": self._ctl_node(node)})
        ops.append({"op": "replace", "target": "st_nm",
                    "node": {"type": "status", "id": "st_nm",
                             "props": {"state": "done",
                                       "text": self._st_text()}}})
        return ops


# ---------------------------------------------------------------- 注册表

TEMPLATES: dict[str, type[Template]] = {
    t.id: t for t in (DirInventory, TextSummary, ModelQA, CleanSweep,
                      Ledger, ControlPanel, ComponentGallery, DeepNest,
                      GridMatrix, MatrixNest)}
