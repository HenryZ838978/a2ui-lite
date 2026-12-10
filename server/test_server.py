"""server/ 单测：session、模板剧本、模型输出修复降级。全部用 FakeModel，不碰真实端点。

跑法：.venv/bin/python -m pytest server/ -q
"""
import asyncio
import json
import os
import time

import pytest

from server.intent import extract_json, parse_ops, degrade_to_text
from server.server import Host, REGISTRY
from server.session import Session
from server.templates import TEMPLATES, ModelQA, DirInventory, LEDGER_ROWS


# ---------------------------------------------------------------- fakes

class FakeWS:
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, s: str) -> None:
        self.sent.append(json.loads(s))

    def frames(self, typ: str) -> list[dict]:
        return [m for m in self.sent if m.get("type") == typ]


class FakeModel:
    """可编程假模型：按 prompt 关键词返回预设输出。"""

    def __init__(self, canned: dict[str, str] | None = None,
                 default: str = ""):
        self.canned = canned or {}
        self.default = default
        self.calls: list[str] = []

    async def chat(self, messages, max_tokens=256, temperature=0.3):
        self.calls.append(messages[-1]["content"])
        for key, val in self.canned.items():
            if key in messages[-1]["content"]:
                return val
        return self.default

    async def chat_stream(self, messages, max_tokens=256, temperature=0.3):
        """M49：把 chat 的结果切成 40 字符块流式吐出——既有测试
        顺带验证流式路径与一次性语义等价。"""
        text = await self.chat(messages, max_tokens, temperature)
        for i in range(0, len(text), 40):
            yield text[i:i + 40]


# ---------------------------------------------------------------- intent

def test_extract_json_fenced():
    text = '好的，这是结果：\n```json\n[{"op":"remove","target":"a"}]\n```\n以上。'
    assert extract_json(text) == [{"op": "remove", "target": "a"}]


def test_extract_json_garbage_returns_none():
    assert extract_json("完全不是 JSON 的输出") is None


def test_parse_ops_wrapped_dict():
    ops = parse_ops('{"ops": [{"op": "remove", "target": "x"}]}')
    assert ops == [{"op": "remove", "target": "x"}]


def test_parse_ops_bad_ops_dropped():
    ops = parse_ops('[{"op": "nuke", "target": "x"},'
                    ' {"op": "remove", "target": "y"}]')
    assert ops == [{"op": "remove", "target": "y"}]


# ---------------------------------------------------------------- session

def test_session_initial_then_patch():
    s = Session("s1", "t")
    init = s.open_frame({"type": "column", "id": "root", "props": {},
                         "children": [{"type": "text", "id": "a",
                                      "props": {"text": "1"}}]})
    assert init["seq"] == 0 and init["type"] == "frame.initial"
    f = s.patch_frame([{"op": "add", "parent": "root", "index": 0,
                        "node": {"type": "text", "id": "b",
                                 "props": {"text": "2"}}}])
    assert f["seq"] == 1
    assert [c["id"] for c in s.tree["children"]] == ["b", "a"]
    assert s.patch_frame([]) is None          # 空 ops 不发帧
    assert s.patch_frame([{"op": "nuke"}]) is None  # 全坏也不炸


# ---------------------------------------------------------------- host + templates

@pytest.fixture(autouse=True)
def _clean_registry():
    """REGISTRY 是进程级全局——测试间必须清空，否则 sid 's1' 跨测试残留
    会撞上 M20 的 session_exists 防护（旧实现靠覆盖兜着，是测试间污染）。
    必须动态取当前绑定：env 解析测试会 importlib.reload(server.server)，
    reload 后 REGISTRY 重绑到新 dict，模块顶部 import 的名字指向旧 dict
    （M43 测试排在 reload 之后首次暴露）。"""
    import server.server as srv_mod
    srv_mod.REGISTRY.clear()
    yield
    srv_mod.REGISTRY.clear()


async def _open(host: Host, template: str, params: dict | None = None):
    await host.handle(json.dumps({"type": "session.open",
                                  "session_id": "s1", "template": template,
                                  "params": params or {}}))
    return host.sessions["s1"]


async def _drain():
    await asyncio.sleep(0)


def test_open_unknown_template():
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s", "template": "nope"}))
        errs = ws.frames("error")
        assert errs and errs[0]["code"] == "unknown_template"
    asyncio.run(run())


def test_dir_inventory_flow():
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "dir_inventory", {"path": "proto"})
        await asyncio.sleep(0.05)
        # 帧序列：initial(seq 0) → ready → patch(seq 1)
        inits = ws.frames("frame.initial")
        assert len(inits) == 1 and inits[0]["seq"] == 0
        patches = sorted(ws.frames("frame.patch"), key=lambda p: p["seq"])
        assert [p["seq"] for p in patches] == list(range(1, len(patches) + 1))
        # 权威树最终状态：skeleton 全没了，status done
        tree = host.sessions["s1"].tree
        ids = _all_ids(tree)
        assert "skel_0" not in ids
        st = [c for c in tree["children"] if c["id"] == "st"][0]
        assert st["props"]["state"] == "done"
        assert "共" in st["props"]["text"]
        # 剧本文件确实在列表里
        names = " ".join(_texts(tree))
        assert "a2ui.py" in names
    asyncio.run(run())


def test_text_summary_good_json():
    canned = '{"points": ["要点一", "要点二"], "conclusion": "结论句", "risks": []}'
    async def run():
        ws = FakeWS()
        host = Host(FakeModel({"压缩": canned}), ws)
        await _open(host, "text_summary")
        await asyncio.sleep(0.05)
        tree = host.sessions["s1"].tree
        texts = _texts(tree)
        assert "要点一" in texts and "结论句" in texts
        assert "skel_points" not in _all_ids(tree)
        pg = [c for c in tree["children"] if c["id"] == "pg"][0]
        assert pg["props"]["value"] == 1.0
    asyncio.run(run())


def test_text_summary_degrades_on_bad_json():
    async def run():
        ws = FakeWS()
        host = Host(FakeModel({"压缩": "模型抽风了，这不是 JSON"}), ws)
        await _open(host, "text_summary")
        await asyncio.sleep(0.05)
        tree = host.sessions["s1"].tree
        # 降级：原文进结论区，帧没断
        texts = _texts(tree)
        assert any("模型抽风" in t for t in texts)
        pg = [c for c in tree["children"] if c["id"] == "pg"][0]
        assert pg["props"]["value"] == 1.0
    asyncio.run(run())


def test_model_qa_stop_interaction():
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(default="一句话回答。"), ws)
        await _open(host, "model_qa", {"n": 5})
        await asyncio.sleep(0)
        # 停止按钮：交互 → 立即 patch + 剧本终止
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "btn_stop", "event": "tap", "value": None}))
        await asyncio.sleep(0.05)
        tree = host.sessions["s1"].tree
        # replace 保 id：btn_stop 变成 status 类型节点
        stop = [n for n in _walk(tree) if n["id"] == "btn_stop"][0]
        assert stop["type"] == "status" and stop["props"]["text"] == "已停止"
        n_done = len([c for c in ws.sent
                      if c.get("type") == "frame.patch"])
        await asyncio.sleep(0.05)
        assert len([c for c in ws.sent
                    if c.get("type") == "frame.patch"]) == n_done  # 不再涨
    asyncio.run(run())


def test_model_error_does_not_break_stream():
    class ExplodingModel:
        async def chat(self, *a, **k):
            raise RuntimeError("model down")
    async def run():
        ws = FakeWS()
        host = Host(ExplodingModel(), ws)
        await _open(host, "text_summary")
        await asyncio.sleep(0.05)
        # 模型炸了：会话还在，帧没断，进度条被替换成……看模板降级路径
        assert host.sessions["s1"] is not None
    asyncio.run(run())


# ---------------------------------------------------------------- helpers

def _all_ids(node: dict, acc: list | None = None) -> list[str]:
    acc = [] if acc is None else acc
    acc.append(node["id"])
    for c in node.get("children", []):
        _all_ids(c, acc)
    return acc


def _walk(node: dict, acc: list | None = None) -> list[dict]:
    acc = [] if acc is None else acc
    acc.append(node)
    for c in node.get("children", []):
        _walk(c, acc)
    return acc


def _texts(node: dict, acc: list | None = None) -> list[str]:
    acc = [] if acc is None else acc
    if node["type"] in ("text", "heading"):
        acc.append(node["props"].get("text", ""))
    for c in node.get("children", []):
        _texts(c, acc)
    return acc


# ---------------------------------------------------------------- M4：session 恢复

def test_session_resume_after_disconnect():
    """断连不清：新连接 session.resume → 当前权威树回放 + seq 续流（M48：不归零）。"""
    async def run():
        ws1 = FakeWS()
        host1 = Host(FakeModel(), ws1)
        await _open(host1, "dir_inventory", {"path": "proto"})
        await asyncio.sleep(0.05)
        tree_before = REGISTRY["s1"].session.tree   # 断连前的权威树
        seq_before = REGISTRY["s1"].session.seq     # 断连前已推进的帧号

        # 连接 1 断（drain finally 只摘挂载，不杀 session）
        Host._detach(host1, REGISTRY["s1"])
        assert REGISTRY["s1"].session.tree is tree_before  # 还活着

        # 连接 2 重连恢复
        ws2 = FakeWS()
        host2 = Host(FakeModel(), ws2)
        await host2.handle(json.dumps({"type": "session.resume",
                                       "session_id": "s1"}))
        inits = ws2.frames("frame.initial")
        assert len(inits) == 1 and inits[0]["seq"] == seq_before
        assert inits[0]["root"] == tree_before      # 树一致（断连期间没丢）
        readys = ws2.frames("session.ready")
        assert readys and readys[0].get("resumed") is True
        assert ws2.frames("error") == []

        # resume 后 patch 从快照 seq 连续续流（客户端 lastSeq=initial.seq 起步）
        await host2._safe_emit("s1", [{"op": "add", "parent": "root", "index": 0,
                                       "node": {"type": "text", "id": "r1",
                                                "props": {"text": "续流"}}}])
        patches = ws2.frames("frame.patch")
        assert [p["seq"] for p in patches] == [seq_before + 1]

        # 显式 close 才真死
        await host2.handle(json.dumps({"type": "session.close",
                                       "session_id": "s1"}))
        assert "s1" not in REGISTRY
    asyncio.run(run())


def test_resume_unknown_session():
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await host.handle(json.dumps({"type": "session.resume",
                                       "session_id": "nope"}))
        errs = ws.frames("error")
        assert errs and errs[0]["code"] == "unknown_session"
    asyncio.run(run())

def test_ledger_template_replaces_only():
    """Token 账本：行在 initial 全量声明，run/交互只 replace value——零 add/remove。"""
    async def run():
        model = FakeModel()
        model.stats = {"calls": 3, "prompt_tokens": 120, "completion_tokens": 80,
                       "errors": 1, "ttfts": [0.083, 0.091, 0.120]}
        ws = FakeWS()
        host = Host(model, ws)
        await _open(host, "ledger")
        await asyncio.sleep(0.05)

        # initial 声明了全部行 + 刷新按钮
        ids = _all_ids(host.sessions["s1"].tree)
        for key, *_ in LEDGER_ROWS:
            assert f"tv_{key}" in ids, f"initial 缺 {key} 行"
        assert "btn_refresh" in ids

        # run 只发 replace：value 文本 + 状态
        patches = ws.frames("frame.patch")
        ops = [op for p in patches for op in p["ops"]]
        assert ops and all(op["op"] == "replace" for op in ops), "只许 replace"
        vals = {op["target"]: op["node"]["props"]["text"] for op in ops}
        assert vals["tv_calls"] == "3 次"
        assert vals["tv_total_tokens"] == "200 tok"
        assert vals["tv_ttft_med"] == "91 ms"
        assert vals["tv_errors"] == "1 次"

        # 刷新交互：同样只 replace，状态带「刷新」
        n_before = len(ws.sent)
        await host.handle(json.dumps({"type": "interaction", "session_id": "s1",
                                      "node_id": "btn_refresh", "event": "tap"}))
        sent = ws.sent[n_before:]
        reops = [op for m in sent if m.get("type") == "frame.patch"
                 for op in m["ops"]]
        assert reops and all(op["op"] == "replace" for op in reops)
        st = [op for op in reops if op["target"] == "st"][0]
        assert "刷新" in st["node"]["props"]["text"]
        vals2 = {op["target"]: op["node"]["props"]["text"]
                 for op in reops if op["target"].startswith("tv_")}
        assert vals2["tv_calls"] == "3 次"


def test_ledger_endpoint_observability():
    """M56：模型端点切换/回切/探活计数进账本（多端点可观测）。"""
    async def run():
        model = FakeModel()
        model.stats = {"calls": 9, "prompt_tokens": 90, "completion_tokens": 60,
                       "errors": 2, "ttfts": [0.1],
                       "active_endpoint": "2/2", "failovers": 3,
                       "fallbacks": 1, "probe_ok": 5}
        ws = FakeWS()
        host = Host(model, ws)
        await _open(host, "ledger")
        await asyncio.sleep(0.05)
        patches = ws.frames("frame.patch")
        ops = [op for p in patches for op in p["ops"]]
        vals = {op["target"]: op["node"]["props"]["text"] for op in ops}
        assert vals["tv_active_endpoint"] == "2/2"
        assert vals["tv_failovers"] == "3 次"
        assert vals["tv_fallbacks"] == "1 次"
        assert vals["tv_probe_ok"] == "5 次"
        # initial 全量声明了这 4 行（重排门：零 add/remove）
        ids = _all_ids(host.sessions["s1"].tree)
        for key in ("tv_active_endpoint", "tv_failovers",
                    "tv_fallbacks", "tv_probe_ok"):
            assert key in ids
    asyncio.run(run())


def test_control_panel_roundtrip():
    """M61：五类控件逐个交互，server 应答控件值 replace + 回显行更新。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "control_panel")
        await asyncio.sleep(0.05)

        async def interact(node, event, value=None):
            msg = {"type": "interaction", "session_id": "s1",
                   "node_id": node, "event": event}
            if value is not None:
                msg["value"] = value
            await host.handle(json.dumps(msg))
            await asyncio.sleep(0.05)

        await interact("tg_power", "toggle", True)
        await interact("sl_vol", "change", 77)
        await interact("sel_mode", "change", "高")
        await interact("tf_note", "submit", "明早大扫除")
        await interact("btn_commit", "tap")

        tree = host.sessions["s1"].tree
        nodes = {n["id"]: n for n in _walk(tree)}
        assert nodes["tg_power"]["props"]["value"] is True
        assert nodes["sl_vol"]["props"]["value"] == 77
        assert nodes["sel_mode"]["props"]["value"] == "高"
        assert nodes["tf_note"]["props"]["value"] == "明早大扫除"
        echo = nodes["st_echo"]["props"]
        assert "已提交" in echo["text"] and "档位=高" in echo["text"]
        assert "音量=77" in echo["text"] and "明早大扫除" in echo["text"]
        assert echo["state"] == "done"
        # 每次 ctrl 交互应答 2 ops（控件 replace + 回显 replace），
        # run() 的 done 回显 1 帧：seq 从 1 起连续
        patches = sorted(ws.frames("frame.patch"), key=lambda p: p["seq"])
        assert [p["seq"] for p in patches] == list(range(1, len(patches) + 1))
        assert not ws.frames("error")
    asyncio.run(run())


def test_control_panel_bad_values():
    """M61：坏值静默忽略（空 ops 不发空帧），树不脏。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "control_panel")
        await asyncio.sleep(0.05)
        n_before = len(ws.frames("frame.patch"))

        # 档位不在选项里 / slider 非数值 → 不应答不发帧
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "sel_mode", "event": "change", "value": "超"}))
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "sl_vol", "event": "change", "value": "很响"}))
        await asyncio.sleep(0.05)
        assert len(ws.frames("frame.patch")) == n_before

        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert nodes["sel_mode"]["props"]["value"] == "中"   # 初值未动
        assert nodes["sl_vol"]["props"]["value"] == 30
    asyncio.run(run())


def test_component_gallery_covers_five():
    """M62：grid/list/image/divider/container 五类（此前零模板产出）
    经 patch 进树 + PNG 生成。"""
    import os
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "component_gallery")
        await asyncio.sleep(0.3)   # run() 有文件 IO（PNG）
        tree = host.sessions["s1"].tree
        nodes = {n["id"]: n for n in _walk(tree)}
        # 五类全覆盖：container 在 initial，其余四类经 patch
        assert nodes["wrap"]["type"] == "container"
        for nid, t in (("gr", "grid"), ("ls", "list"), ("img", "image"),
                       ("dv", "divider")):
            assert nodes[nid]["type"] == t
        assert nodes["gr"]["props"]["cols"] == 3
        assert len(nodes["gr"]["children"]) == 6
        assert nodes["ls"]["props"]["title"] == "覆盖清单"
        assert nodes["img"]["props"]["src"].startswith("file://")
        assert os.path.getsize("/tmp/a2ui_gallery.png") > 500
        # skeleton 移除（骨架先行纪律：占位只在 initial）
        assert "skel_g" not in _all_ids(tree)
        patches = sorted(ws.frames("frame.patch"), key=lambda p: p["seq"])
        assert [p["seq"] for p in patches] == list(range(1, len(patches) + 1))
        assert not ws.frames("error")
    asyncio.run(run())


def test_component_gallery_n_param():
    """M66：n 参数驱动 grid/list 规模 + 坏值回落默认不炸锅。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "component_gallery", {"n": 50})
        await asyncio.sleep(0.3)
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "gb_49" in nodes and "lt_49" in nodes      # n=50 首尾都在
        assert "gb_50" not in nodes and "lt_50" not in nodes
        assert len(nodes["gr"]["children"]) == 50
        assert len(nodes["ls"]["children"]) == 50
        assert "n=50" in nodes["st"]["props"]["text"]
        # 负数 → 钳到 1；非数值 → 回落默认 6（s2 独立实例）
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s2",
                                      "template": "component_gallery",
                                      "params": {"n": -5}}))
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s3",
                                      "template": "component_gallery",
                                      "params": {"n": "很多"}}))
        await asyncio.sleep(0.3)
        t2 = _all_ids(host.sessions["s2"].tree)
        t3 = _all_ids(host.sessions["s3"].tree)
        assert "gb_0" in t2 and "gb_1" not in t2
        assert "gb_5" in t3 and "gb_6" not in t3
        assert not ws.frames("error")
    asyncio.run(run())


def test_deep_nest_depth_param():
    """M71：deep_nest depth 驱动嵌套链规模 + 坏值回落 + 完成态收尾。

    链深恰好贴 proto MAX_DEPTH=32（nest_i 子树内深度 i，leaf 32），
    既是守卫不误伤的实测，也是模板结构的口径锚。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "deep_nest", {"depth": 10})
        await asyncio.sleep(0.3)
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "nest_0" in nodes and "nest_9" in nodes
        assert "nest_10" not in nodes and "leaf" in nodes
        # 嵌套链连通：nest_0 = row_0 + nest_1（每层行 + 下一层）
        assert [c["id"] for c in nodes["nest_0"]["children"]] == ["row_0",
                                                                 "nest_1"]
        assert nodes["st_nest"]["props"]["state"] == "done"   # 完成态收尾
        assert "10 层" in nodes["st_nest"]["props"]["text"]
        # 上界钳 32；非数值回落默认 32（s2/s3 独立实例）
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s2",
                                      "template": "deep_nest",
                                      "params": {"depth": 999}}))
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s3",
                                      "template": "deep_nest",
                                      "params": {"depth": "深"}}))
        await asyncio.sleep(0.3)
        t2 = _all_ids(host.sessions["s2"].tree)
        t3 = _all_ids(host.sessions["s3"].tree)
        assert "nest_31" in t2 and "nest_32" not in t2
        assert "nest_31" in t3
        assert not ws.frames("error")
    asyncio.run(run())


def test_deep_nest_interactions():
    """M77：深树交互回写——计数精确、控件权威回显、嵌套链不动。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "deep_nest", {"depth": 32})
        await asyncio.sleep(0.3)

        async def tap(node_id: str, event: str, value=None):
            n0 = len(ws.frames("frame.patch"))
            await host.handle(json.dumps(
                {"type": "interaction", "session_id": "s1",
                 "node_id": node_id, "event": event, "value": value}))
            await asyncio.sleep(0.02)
            return len(ws.frames("frame.patch")) - n0

        assert await tap("btn_tick", "tap") == 1
        assert await tap("btn_tick", "tap") == 1
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "交互 2 次" in nodes["st_nest"]["props"]["text"]
        assert await tap("tg_fold", "toggle", True) == 1
        assert await tap("sel_gear", "change", "深") == 1
        assert await tap("sel_gear", "change", "超深") == 0   # 非法档位静默
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert nodes["tg_fold"]["props"]["value"] is True
        assert nodes["sel_gear"]["props"]["value"] == "深"
        assert nodes["st_nest"]["props"]["state"] == "done"
        # 嵌套链未动：首尾层 + 叶子都在
        assert "nest_0" in nodes and "nest_31" in nodes and "leaf" in nodes
        assert not ws.frames("error")
    asyncio.run(run())


def test_grid_matrix_n_param():
    """M72：grid_matrix 嵌套结构（外 grid 2 列 × cell 含 3×3 小
    grid）+ n 驱动 + 坏值回落 + 完成态。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "grid_matrix", {"n": 8})
        await asyncio.sleep(0.3)
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "gm" in nodes and nodes["gm"]["type"] == "grid"
        assert len(nodes["gm"]["children"]) == 8            # 外层 n 个 cell
        assert "cell_0" in nodes and "cell_7" in nodes
        assert "cell_8" not in nodes
        # cell = 标签 + 3×3 小 grid（grid 嵌 grid 是本门口径）
        assert nodes["cell_0"]["type"] == "column"
        assert [c["id"] for c in nodes["cell_0"]["children"]] == ["cl_0", "ig_0"]
        assert len(nodes["ig_0"]["children"]) == 9
        assert nodes["ig_4"]["props"]["cols"] == 3
        assert nodes["st_m"]["props"]["state"] == "done"
        assert "8 块" in nodes["st_m"]["props"]["text"]
        # 负数钳 1；非数值回落默认 20（s2/s3 独立实例）
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s2",
                                      "template": "grid_matrix",
                                      "params": {"n": -3}}))
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s3",
                                      "template": "grid_matrix",
                                      "params": {"n": "块"}}))
        await asyncio.sleep(0.3)
        t2 = _all_ids(host.sessions["s2"].tree)
        t3 = _all_ids(host.sessions["s3"].tree)
        assert "cell_0" in t2 and "cell_1" not in t2
        assert "cell_19" in t3 and "cell_20" not in t3
        assert not ws.frames("error")
    asyncio.run(run())


def test_matrix_nest_structure():
    """M87：matrix_nest 宽 × 深组合树（外 grid n cell × 每 cell d 层
    链）+ n/d 驱动 + 坏值回落 + 完成态。

    树深口径锚：root(0) + gm(1) + 链顶容器(2) + d 层链 + 叶 badge
    = 2 + d；d 默认 29 → 31，贴 proto MAX_DEPTH=32 上限内（cell 即链顶）。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "matrix_nest", {"n": 5, "d": 10})
        await asyncio.sleep(0.3)
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "gm" in nodes and nodes["gm"]["type"] == "grid"
        assert len(nodes["gm"]["children"]) == 5            # 外层 n 个 cell
        assert nodes["gm"]["children"][0]["id"] == "nc_0_0"  # cell 即链顶
        # 链连通：nc_0_0 = 行 text + 下一层（deep_nest 同款口径）
        assert [c["id"] for c in nodes["nc_0_0"]["children"]] == \
            ["nl_0_0", "nc_0_1"]
        assert "nc_0_9" in nodes and "nc_0_10" not in nodes   # d 层封口
        assert "nb_4" in nodes and "nb_5" not in nodes         # 每 cell 链底徽章
        assert nodes["nb_0"]["props"]["tone"] == "info"
        assert nodes["st_nm"]["props"]["state"] == "done"
        assert "5 链 × 10 层" in nodes["st_nm"]["props"]["text"]
        # 节点数代码同剧本推导：每 cell = d 容器 + d 行 text + 1 链底徽章；
        # 外加 root/gm/it_row(含 3 控件)/st_nm
        assert len(_walk(host.sessions["s1"].tree)) == 5 * (2 * 10 + 1) + 7
        # d 上界 28（总深 31 贴 MAX_DEPTH 内）；坏 n/d 回落默认（s2/s3 独立实例）
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s2",
                                      "template": "matrix_nest",
                                      "params": {"n": 2, "d": 999}}))
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s3",
                                      "template": "matrix_nest",
                                      "params": {"n": "链", "d": "层"}}))
        await asyncio.sleep(0.3)
        t2 = _all_ids(host.sessions["s2"].tree)
        t3 = _all_ids(host.sessions["s3"].tree)
        assert "nc_0_28" in t2 and "nc_0_29" not in t2       # d 钳 29
        assert "nc_19_0" in t3 and "nc_20_0" not in t3       # n 回落 20
        assert not ws.frames("error")
    asyncio.run(run())


def test_grid_matrix_interactions():
    """M73：重树下交互回写——计数精确、控件权威回显、树结构不动。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "grid_matrix", {"n": 100})
        await asyncio.sleep(0.3)

        async def tap(node_id: str, event: str, value=None):
            n0 = len(ws.frames("frame.patch"))
            await host.handle(json.dumps(
                {"type": "interaction", "session_id": "s1",
                 "node_id": node_id, "event": event, "value": value}))
            await asyncio.sleep(0.02)
            return len(ws.frames("frame.patch")) - n0

        # button：1 patch（只有 st_m 回写）
        assert await tap("btn_bump", "tap") == 1
        assert await tap("btn_bump", "tap") == 1
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert "交互 2 次" in nodes["st_m"]["props"]["text"]
        # toggle：1 patch（控件回显 + st_m 两 op 一帧）
        assert await tap("tg_run", "toggle", True) == 1
        # select：合法档位回写 1 patch；非法档位静默 0 patch
        assert await tap("sel_step", "change", "重") == 1
        assert await tap("sel_step", "change", "超重") == 0
        nodes = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        assert nodes["tg_run"]["props"]["value"] is True
        assert nodes["sel_step"]["props"]["value"] == "重"
        assert "交互 2 次" in nodes["st_m"]["props"]["text"]
        assert nodes["st_m"]["props"]["state"] == "done"
        # 大 grid 结构未动：100 cell 仍在、末尾徽章仍在
        gm = nodes["gm"]
        assert len(gm["children"]) == 100
        assert "ib_99_8" in nodes
        assert not ws.frames("error")
    asyncio.run(run())


def test_control_panel_session_isolation():
    """M64：两个 session 各自 ControlPanel 实例，交叉交互不串扰。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "control_panel")           # s1
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "s2",
                                      "template": "control_panel",
                                      "params": {}}))
        await asyncio.sleep(0.05)
        # s1 交互：开 + 音量 90
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "tg_power", "event": "toggle", "value": True}))
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "sl_vol", "event": "change", "value": 90}))
        await asyncio.sleep(0.05)
        # s2 只动档位
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s2",
             "node_id": "sel_mode", "event": "change", "value": "高"}))
        await asyncio.sleep(0.05)
        t1 = {n["id"]: n for n in _walk(host.sessions["s1"].tree)}
        t2 = {n["id"]: n for n in _walk(host.sessions["s2"].tree)}
        assert t1["tg_power"]["props"]["value"] is True
        assert t1["sl_vol"]["props"]["value"] == 90
        assert t1["sel_mode"]["props"]["value"] == "中"   # s2 的档位没漏进 s1
        assert t2["tg_power"]["props"]["value"] is False  # s1 的开关没漏进 s2
        assert t2["sl_vol"]["props"]["value"] == 30
        assert t2["sel_mode"]["props"]["value"] == "高"
    asyncio.run(run())


def test_session_pause_blocks_and_resumes():
    """pause：剧本在 emit 点挂起（patch 停产）；unpause：原 seq 连续续流。"""
    from server.templates import Template as _Tpl, Ctx as _Ctx

    class Dripper(_Tpl):
        id, title, needs_model = "dripper", "滴灌", False

        def initial_tree(self, params):
            return {"type": "column", "id": "root", "props": {},
                    "children": [{"type": "text", "id": "st",
                                  "props": {"text": "--"}}]}

        async def run(self, ctx, params):
            for i in range(5):
                await ctx.emit([{"op": "replace", "target": "st",
                                 "node": {"type": "text", "id": "st",
                                          "props": {"text": f"滴 {i}"}}}])
                await asyncio.sleep(0.02)

    TEMPLATES["dripper"] = Dripper
    try:
        async def run():
            ws = FakeWS()
            host = Host(FakeModel(), ws)
            await _open(host, "dripper", {})
            await asyncio.sleep(0.05)
            n0 = len(ws.frames("frame.patch"))
            assert n0 >= 1, "剧本应已开始滴"

            # pause：剧本停长
            await host.handle(json.dumps({"type": "session.pause",
                                          "session_id": "s1"}))
            await asyncio.sleep(0.2)
            n1 = len(ws.frames("frame.patch"))
            assert n1 == n0, f"pause 后 patch 停产（{n0} -> {n1}）"
            await asyncio.sleep(0.2)
            assert len(ws.frames("frame.patch")) == n1, "pause 保持停产"

            # unpause：续流，seq 连续
            await host.handle(json.dumps({"type": "session.unpause",
                                          "session_id": "s1"}))
            await asyncio.sleep(0.3)
            seqs = [p["seq"] for p in ws.frames("frame.patch")]
            assert seqs == list(range(1, len(seqs) + 1)), f"seq 连续: {seqs}"
            assert len(seqs) == 5, f"5 滴全部送达: {seqs}"
            texts = [op["node"]["props"]["text"]
                     for p in ws.frames("frame.patch") for op in p["ops"]]
            assert texts == [f"滴 {i}" for i in range(5)], f"内容原序: {texts}"

            # 未知 session 的 pause 报 unknown_session
            ws2 = FakeWS()
            host2 = Host(FakeModel(), ws2)
            await host2.handle(json.dumps({"type": "session.pause",
                                           "session_id": "nope"}))
            errs = ws2.frames("error")
            assert errs and errs[0]["code"] == "unknown_session"
        asyncio.run(run())
    finally:
        del TEMPLATES["dripper"]


def test_pause_message_validation():
    """pause/unpause 消息级校验：非 dict 缺 session_id / 空串 → bad_session_msg。"""
    async def run():
        for bad in ({"type": "session.pause"},
                    {"type": "session.pause", "session_id": ""},
                    {"type": "session.unpause", "session_id": "   "}):
            ws = FakeWS()
            host = Host(FakeModel(), ws)
            await host.handle(json.dumps(bad))
            errs = ws.frames("error")
            assert errs and errs[0]["code"] == "bad_session_msg", bad

        # 合法结构 + 不存在的 id → 仍是 unknown_session（生命周期层）
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await host.handle(json.dumps({"type": "session.unpause",
                                      "session_id": "nope"}))
        errs = ws.frames("error")
        assert errs and errs[0]["code"] == "unknown_session"
    asyncio.run(run())


def test_dir_inventory_batches_by_bytes_and_ops(caplog):
    """分批双门：长名目录每帧 ops ≤800 且全量送达；超大单帧 send 打警告。"""
    import logging
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        # APFS 文件名上限 255B：200 个长名文件，行重但 ops 不到 800
        for i in range(200):
            open(os.path.join(td, f"{i:03d}_" + "x" * 240), "w").close()

        async def run():
            ws = FakeWS()
            host = Host(FakeModel(), ws)
            s = await _open(host, "dir_inventory", {"path": td})
            await asyncio.sleep(0.5)
            patches = ws.frames("frame.patch")
            assert patches, "应有分批 patch"
            for p in patches:
                assert len(p["ops"]) <= 800
                assert len(json.dumps(p)) < 900_000
            names = [op["node"]["children"][1]["props"]["text"]
                     for p in patches for op in p["ops"]
                     if op["op"] == "add"]
            assert len(names) == 200, f"200 行全量送达: {len(names)}"
            # 权威树也齐（root + hd + st + rows + 200 行 ×3 节点）
            def count(n):
                return 1 + sum(count(c) for c in n.get("children", []))
            assert count(s.tree) == 4 + 200 * 3

            # 超大单帧：send 打 oversized 警告且仍然发出去
            big = {"type": "frame.patch", "session_id": "s1", "seq": 99,
                   "ops": [{"op": "replace", "target": "st",
                            "node": {"type": "text", "id": "st",
                                     "props": {"text": "x" * 950_000}}}]}
            with caplog.at_level(logging.WARNING, logger="a2ui.host"):
                await host.send(big)
            assert any("oversized" in r.message for r in caplog.records)
            assert ws.frames("frame.patch")[-1]["seq"] == 99
        asyncio.run(run())


def test_model_outage_degrades_via_progress_node():
    """模型挂了：降级 patch 找到模板自己的指示节点（text_summary 是 pg 不是
    st），保 id 替换成 error 状态——骨架/布局不动，不断流。"""
    from server.modelclient import ModelError

    class DeadModel:
        async def chat(self, *a, **k):
            raise ModelError("connection refused")

        async def chat_stream(self, *a, **k):
            raise ModelError("connection refused")
            yield  # pragma: no cover  # 使其成为 async 生成器
        stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                 "errors": 1, "ttfts": []}

    async def run():
        ws = FakeWS()
        host = Host(DeadModel(), ws)
        s = await _open(host, "text_summary", {})
        await asyncio.sleep(0.3)
        patches = ws.frames("frame.patch")
        errs = [op for p in patches for op in p["ops"]
                if op["op"] == "replace"
                and op["node"]["props"].get("state") == "error"]
        assert errs, f"应有降级 error patch: {patches}"
        assert errs[0]["target"] == "pg", "text_summary 的指示节点是 pg"
        assert errs[0]["node"]["id"] == "pg", "replace 保 id"
        assert not ws.frames("error"), "session 级不报 error 帧"
        # 权威树上真的生效
        def find(n, t):
            if n.get("type") == t:
                return n
            for c in n.get("children", []):
                if (r := find(c, t)):
                    return r
        st = find(s.tree, "status")
        assert st and st["props"]["state"] == "error"
        assert st["props"]["text"].startswith("模型不可用")
    asyncio.run(run())


def test_interaction_during_pause_does_not_block_unpause():
    """M17 pause 下交互语义：pause 期间用户交互（后台 tab 上点停止/确认）不能
    阻塞连接的消息循环——否则紧随其后的 session.unpause 排在 drain 队列里
    永远到不了（死锁）。交互是用户主动操作：反馈穿透 pause 立即 emit。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(default="一句话回答。"), ws)
        await _open(host, "model_qa", {"n": 5})
        await asyncio.sleep(0.05)

        await host.handle(json.dumps({"type": "session.pause",
                                      "session_id": "s1"}))
        # pause 期间交互：必须在有限时间内返回（不能挂住消息循环）
        await asyncio.wait_for(host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "btn_stop", "event": "tap", "value": None})), 2)
        # unpause 紧随其后必须也能处理（死锁场景的核心断言）
        await asyncio.wait_for(host.handle(json.dumps(
            {"type": "session.unpause", "session_id": "s1"})), 2)
        await asyncio.sleep(0.2)

        # 交互反馈真的生效了：btn_stop 变「已停止」status
        stop = [n for n in _walk(REGISTRY["s1"].session.tree)
                if n["id"] == "btn_stop"][0]
        assert stop["type"] == "status" and stop["props"]["text"] == "已停止"
        # 剧本也被停止信号终止：不再有新 patch
        n0 = len(ws.frames("frame.patch"))
        await asyncio.sleep(0.15)
        assert len(ws.frames("frame.patch")) == n0
    asyncio.run(run())


# ---------------------------------------------------------------- M19 慢/挂死模型


def test_model_client_timeout_on_stalled_endpoint():
    """M19 挂死模型：端点收下请求后永不响应，ModelClient(timeout=) 必须在
    超时窗口内抛 ModelError（降级路径的触发源），而不是无限挂起。"""
    import socket
    import threading
    import time
    from server.modelclient import ModelClient, ModelError

    # 收下连接后挂着不回的假端点
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def hold():
        conns = []
        try:
            while True:
                c, _ = srv.accept()
                conns.append(c)   # 收下不回，也不关
        except OSError:
            pass
    threading.Thread(target=hold, daemon=True).start()

    async def run():
        mc = ModelClient(base_url=f"http://localhost:{port}", timeout=0.5)
        t0 = time.perf_counter()
        with pytest.raises(ModelError):
            await asyncio.wait_for(mc.chat([{"role": "user", "content": "q"}]),
                                   timeout=5)
        # 真的是超时触发（不是连接失败——那也会是 ModelError 但瞬间返回）
        assert time.perf_counter() - t0 >= 0.4, "必须等满超时窗口"
        assert mc.stats["errors"] == 1
    try:
        asyncio.run(run())
    finally:
        srv.close()


def test_make_model_client_reads_timeout_env(monkeypatch):
    """A2UI_MODEL_TIMEOUT env 解析（M19：挂死模型演练用的可配超时）。"""
    from server.server import make_model_client

    monkeypatch.setenv("A2UI_MODEL_TIMEOUT", "3")
    assert make_model_client().timeout == 3.0
    monkeypatch.delenv("A2UI_MODEL_TIMEOUT")
    assert make_model_client().timeout == 120.0


# ---------------------------------------------------------------- M20 多客户端并发


def test_duplicate_sid_open_rejected():
    """M20：sid 已被另一连接占用时再 open 必须拒绝（error session_exists），
    而不是覆盖 REGISTRY——覆盖会让旧剧本任务继续跑、emit 打进新 LiveSession
    的 seq，两个剧本交错污染一棵树。"""
    async def run():
        ws1 = FakeWS()
        host1 = Host(FakeModel(default="回答。"), ws1)
        await host1.handle(json.dumps({"type": "session.open",
                                       "session_id": "dup1",
                                       "template": "model_qa",
                                       "params": {"n": 2}}))
        # 另一个连接（自己的 Host/FakeWS）open 同一 sid
        ws2 = FakeWS()
        host2 = Host(FakeModel(default="回答。"), ws2)
        await host2.handle(json.dumps({"type": "session.open",
                                       "session_id": "dup1",
                                       "template": "model_qa",
                                       "params": {"n": 2}}))
        errs = [m for m in ws2.sent if m.get("type") == "error"]
        assert errs and errs[0]["code"] == "session_exists", ws2.sent
        # 原 session 不受影响：host1 仍持有它，剧本继续跑
        await asyncio.sleep(0.3)
        sid_frames = [m for m in ws1.sent if m.get("session_id") == "dup1"]
        assert any(m["type"] == "frame.patch" for m in sid_frames), \
            "原连接的剧本应继续产出 patch"
        # REGISTRY 里只有一个 dup1，且属于 host1
        assert REGISTRY["dup1"].session is host1.sessions["dup1"]
    asyncio.run(run())


def test_two_hosts_resume_fanout():
    """M20：同一 sid 的合法多连接是 session.resume——fanout 到两个连接。"""
    class SlowFake:
        """每题 0.4s：保证 resume 时剧本还在跑（fanout 有后续 patch 可收）。"""
        async def chat(self, messages, max_tokens=256, temperature=0.3):
            await asyncio.sleep(0.4)
            return "回答。"

        async def chat_stream(self, messages, max_tokens=256,
                              temperature=0.3):
            await asyncio.sleep(0.4)
            yield "回答。"

    async def run():
        ws1 = FakeWS()
        host1 = Host(SlowFake(), ws1)
        await host1.handle(json.dumps({"type": "session.open",
                                       "session_id": "fan1",
                                       "template": "model_qa",
                                       "params": {"n": 3}}))
        await asyncio.sleep(0.1)
        # 第二个连接 resume 同一 sid（此时第 1 题还没答完）
        ws2 = FakeWS()
        host2 = Host(SlowFake(), ws2)
        await host2.handle(json.dumps({"type": "session.resume",
                                        "session_id": "fan1"}))
        inits = [m for m in ws2.sent if m.get("type") == "frame.initial"]
        assert inits and inits[0]["session_id"] == "fan1"
        # 0.4s > 一题时长（0.1 open + resume 后 0.4s 保证第 1 题答完，
        # fanout 有 patch 可收——0.3 会压在边界上偶发 flake）
        await asyncio.sleep(0.4)
        # fanout：ws2 在 resume 之后也收到了新 patch
        later = [m for m in ws2.sent
                 if m.get("type") == "frame.patch"
                 and m["seq"] > inits[0]["seq"]]
        assert later, "resume 后 fanout 应让新连接继续收到 patch"
    asyncio.run(run())


# ---------------------------------------------------------------- M26 畸形输入

@pytest.mark.parametrize("raw", [
    "not json{{{",
    "[1, 2, 3]",
    "42",
    '"a string"',
    "null",
])
def test_non_dict_json_dropped_without_raising(raw):
    """M26：合法 JSON 但非 dict（数组/数字/字符串/null）——handle() 只丢
    坏消息本身，不能 .get 崩掉（红测抓到：一条坏消息断整条连接，
    连接上所有活跃 session 陪葬）。"""
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(default="回答。"), ws)
        await host.handle(raw)          # 修复前：AttributeError
        await host.handle(json.dumps(
            {"type": "session.open", "session_id": "mal1",
             "template": "model_qa", "params": {"n": 1}}))
        await asyncio.sleep(0.2)
        assert ws.frames("frame.initial"), "坏消息后正常 open 仍工作"
    asyncio.run(run())


# ---------------------------------------------------------------- M27 intent fuzz

@pytest.mark.parametrize("bad", [None, 42, {"ops": 1}, [1, 2], {"a": "b"}])
def test_degrade_to_text_never_raises_on_non_str(bad):
    """M27 fuzz 契约：intent 模块对任意输入永不抛异常。
    红测抓到：degrade_to_text(42)/({...}) 对非 str 崩 .strip()。"""
    r = degrade_to_text(bad)
    assert isinstance(r, list) and len(r) == 1
    assert r[0]["node"]["type"] == "text"
    assert r[0]["node"]["props"]["text"]  # 非空


# ---------------------------------------------------------------- M34 detach TTL

def test_detach_ttl_env(monkeypatch):
    """M34：DETACH_TTL 可配（A2UI_DETACH_TTL env，默认 600）——
    探针用短 TTL 实测过期回收路径。"""
    import importlib
    import server.server as srv_mod
    monkeypatch.setenv("A2UI_DETACH_TTL", "35")
    importlib.reload(srv_mod)
    assert srv_mod.DETACH_TTL == 35.0
    monkeypatch.setenv("A2UI_DETACH_TTL", "1.5")
    importlib.reload(srv_mod)
    assert srv_mod.DETACH_TTL == 1.5
    monkeypatch.delenv("A2UI_DETACH_TTL")
    importlib.reload(srv_mod)
    assert srv_mod.DETACH_TTL == 600.0


# ---------------------------------------------------------------- M43 慢消费者

class JammedWS(FakeWS):
    """背压模拟：置 jam 后 send 永远挂住（客户端不读，TCP 窗口关死）。"""

    def __init__(self):
        super().__init__()
        self.jam = False
        self.closed = False

    async def send(self, s: str) -> None:
        if self.jam:
            await asyncio.sleep(999)
        await super().send(s)

    async def close(self) -> None:
        self.closed = True


def _registry():
    """动态取当前 REGISTRY 绑定（reload 安全，见 _clean_registry 注释）。"""
    import server.server as srv_mod
    return srv_mod.REGISTRY


def test_slow_consumer_cut_off_and_fanout_survives(monkeypatch):
    """M43：fanout 是串行 await——一个不读帧的挂死消费者会饿死同 session
    的其他连接。红测证实后修：send 包 wait_for(SEND_TIMEOUT)，超时断开
    慢消费者（必须断连接，不能只 detach——否则 interaction 静默丢失），
    fanout 继续把帧发给其他 host。"""
    monkeypatch.setattr("server.server.SEND_TIMEOUT", 0.3)

    class SlowModel:
        async def chat(self, messages, max_tokens=256, temperature=0.3):
            await asyncio.sleep(0.25)
            return "回答。"

        async def chat_stream(self, messages, max_tokens=256,
                              temperature=0.3):
            await asyncio.sleep(0.25)
            yield "回答。"

    async def run():
        ws1 = JammedWS()
        host1 = Host(SlowModel(), ws1)
        await host1.handle(json.dumps({"type": "session.open",
                                        "session_id": "jam1",
                                        "template": "model_qa",
                                        "params": {"n": 3}}))
        ws1.jam = True          # 从现在起这个连接不读帧（send 挂死）
        # 第二个连接 resume 同一 sid（剧本还在跑）
        ws2 = FakeWS()
        host2 = Host(SlowModel(), ws2)
        await host2.handle(json.dumps({"type": "session.resume",
                                        "session_id": "jam1"}))
        init_seq = [m for m in ws2.sent
                    if m.get("type") == "frame.initial"][0]["seq"]
        await asyncio.sleep(1.5)   # > 3 题 × 0.25s + SEND_TIMEOUT
        live = _registry()["jam1"]
        # 慢消费者被断开 + 摘除，不拖累 fanout
        assert ws1.closed, "背压超时的连接应被 close"
        assert host1 not in live.hosts, "慢消费者应被 detach"
        assert host2 in live.hosts
        # 关键：host2 没被饿死——resume 之后持续收到 patch
        later = [m for m in ws2.sent if m.get("type") == "frame.patch"
                 and m["seq"] > init_seq]
        assert later, "慢消费者挂死时 fanout 不能饿死其他 host"
        # 剧本继续跑完（权威树推进，内容不丢）：progress 3/3 + 3 个 OK badge
        pg = [n for n in _walk(live.session.tree)
              if n.get("type") == "progress"][0]
        assert pg["props"]["label"] == "3/3"
        badges = [n for n in _walk(live.session.tree)
                  if n.get("type") == "badge"
                  and n["props"].get("text") == "OK"]
        assert len(badges) == 3
    asyncio.run(run())


def test_fast_consumer_not_cut_off(monkeypatch):
    """M43 对照：正常读帧的连接不会被 SEND_TIMEOUT 误伤。"""
    monkeypatch.setattr("server.server.SEND_TIMEOUT", 0.3)

    async def run():
        ws = FakeWS()
        host = Host(FakeModel(default="回答。"), ws)
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "fast1",
                                      "template": "model_qa",
                                      "params": {"n": 3}}))
        await asyncio.sleep(0.5)
        # 正常路径：host 仍在 session 上，帧正常到达
        assert host in _registry()["fast1"].hosts
        assert len([m for m in ws.sent if m.get("type") == "frame.patch"]) >= 3
    asyncio.run(run())


def test_send_timeout_env(monkeypatch):
    """M43：SEND_TIMEOUT 可配（A2UI_SEND_TIMEOUT env，默认 5）——
    探针/回归可用更短超时实测断开路径。"""
    import importlib
    import server.server as srv_mod
    monkeypatch.setenv("A2UI_SEND_TIMEOUT", "1.5")
    importlib.reload(srv_mod)
    assert srv_mod.SEND_TIMEOUT == 1.5
    monkeypatch.delenv("A2UI_SEND_TIMEOUT")
    importlib.reload(srv_mod)
    assert srv_mod.SEND_TIMEOUT == 5.0


# ---------------------------------------------------------------- M45 握手背压

def test_jammed_open_still_starts_script(monkeypatch):
    """M45：on_open 的握手帧（initial/ready）发给挂死连接时不能无限期
    阻塞 drain——超时（SEND_TIMEOUT）断开连接，但剧本任务必须照常起：
    session 已注册、树继续长，客户端恢复后走 resume 拿长满的树。
    （M44 回归 round 2 实测：洪水灌满缓冲后开锅，on_open 挂在
    session.ready 上，剧本根本没起来，resume 只拿到骨架。）"""
    import time
    monkeypatch.setattr("server.server.SEND_TIMEOUT", 0.3)

    class SlowModel:
        async def chat(self, messages, max_tokens=256, temperature=0.3):
            await asyncio.sleep(0.25)
            return "回答。"

        async def chat_stream(self, messages, max_tokens=256,
                              temperature=0.3):
            await asyncio.sleep(0.25)
            yield "回答。"

    async def run():
        ws = JammedWS()
        ws.jam = True
        host = Host(SlowModel(), ws)
        t0 = time.monotonic()
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "jamopen",
                                      "template": "model_qa",
                                      "params": {"n": 3}}))
        assert time.monotonic() - t0 < 2, "on_open 不能无限期挂住 drain"
        live = _registry()["jamopen"]
        assert live.task is not None, "剧本任务必须被起起来"
        await asyncio.sleep(1.5)   # > 3 题 × 0.25s + SEND_TIMEOUT
        pg = [n for n in _walk(live.session.tree)
              if n.get("type") == "progress"][0]
        assert pg["props"]["label"] == "3/3", "剧本要跑完（权威树在长）"
        assert ws.closed, "挂死连接应被 close"
        assert host not in live.hosts, "应被 detach"
    asyncio.run(run())


def test_jammed_resume_snapshot_cut(monkeypatch):
    """M45：on_resume 的快照发给挂死连接同样不能挂死 drain——超时断开，
    原连接的 host 不受影响。"""
    import time
    monkeypatch.setattr("server.server.SEND_TIMEOUT", 0.3)

    async def run():
        ws0 = FakeWS()
        host0 = Host(FakeModel(default="回答。"), ws0)
        await host0.handle(json.dumps({"type": "session.open",
                                       "session_id": "rs1",
                                       "template": "model_qa",
                                       "params": {"n": 1}}))
        await asyncio.sleep(0.5)
        ws1 = JammedWS()
        ws1.jam = True
        host1 = Host(FakeModel(default="x"), ws1)
        t0 = time.monotonic()
        await host1.handle(json.dumps({"type": "session.resume",
                                      "session_id": "rs1"}))
        assert time.monotonic() - t0 < 2, "on_resume 不能无限期挂住 drain"
        await asyncio.sleep(0.05)   # 给后台 _cut task 一个调度机会
        assert ws1.closed, "挂死连接应被 close"
        assert host1 not in _registry()["rs1"].hosts
        assert host0 in _registry()["rs1"].hosts, "原连接不受影响"
    asyncio.run(run())


def test_open_on_dead_connection_registers_script():
    """M45 顺带：连接已死时开锅，on_open 不再抛异常上炸 drain——
    session 落进 REGISTRY、剧本照跑（断连不清，M4 语义）。"""

    class DeadWS(FakeWS):
        async def send(self, s: str) -> None:
            raise ConnectionError("already closed")

    async def run():
        host = Host(FakeModel(default="回答。"), DeadWS())
        await host.handle(json.dumps({"type": "session.open",
                                      "session_id": "deadopen",
                                      "template": "model_qa",
                                      "params": {"n": 2}}))
        live = _registry()["deadopen"]
        assert live.task is not None, "连接死了剧本也要起来（断连不清）"
        await asyncio.sleep(0.6)
        badges = [n for n in _walk(live.session.tree)
                  if n.get("type") == "badge"
                  and n["props"].get("text") == "OK"]
        assert len(badges) == 2, "权威树长满（resume 可恢复）"
    asyncio.run(run())


# ---------------------------------------------------------------- M46 注册表准入门


def test_registry_cap_rejects_new_open():
    """M46：满 cap 后新 session.open 拒绝（error server_busy），
    REGISTRY 不增长、既有 session 不受影响。此前活跃 session 不计入
    踢除——单连接可以无限开锅，无人值守长跑下 registry 无界。"""
    async def run():
        import server.server as srv_mod
        old_cap = srv_mod.REGISTRY_CAP
        srv_mod.REGISTRY_CAP = 3
        try:
            ws = FakeWS()
            host = Host(FakeModel(default="回答。"), ws)
            for i in range(3):
                await host.handle(json.dumps(
                    {"type": "session.open", "session_id": f"cap_{i}",
                     "template": "model_qa", "params": {"n": 1}}))
            assert len(srv_mod.REGISTRY) == 3
            ws2 = FakeWS()
            host2 = Host(FakeModel(default="回答。"), ws2)
            await host2.handle(json.dumps(
                {"type": "session.open", "session_id": "cap_over",
                 "template": "model_qa", "params": {"n": 1}}))
            errs = [m for m in ws2.sent if m.get("type") == "error"]
            assert errs and errs[0]["code"] == "server_busy", ws2.sent
            assert errs[0]["detail"] == "3"       # 当前占用数，供重试决策
            assert "cap_over" not in srv_mod.REGISTRY
            assert len(srv_mod.REGISTRY) == 3      # 拒绝不开洞
            # 既有 session 不受影响：resume 照常回放
            await host2.handle(json.dumps(
                {"type": "session.resume", "session_id": "cap_0"}))
            assert ws2.frames("frame.initial"), "既有锅仍可 resume"
        finally:
            srv_mod.REGISTRY_CAP = old_cap
    asyncio.run(run())


def test_registry_backfill_after_close():
    """M46：关一口锅腾出位置后新 open 恢复成功——拒绝是背压不是死锁。"""
    async def run():
        import server.server as srv_mod
        old_cap = srv_mod.REGISTRY_CAP
        srv_mod.REGISTRY_CAP = 2
        try:
            ws = FakeWS()
            host = Host(FakeModel(default="回答。"), ws)
            for i in range(2):
                await host.handle(json.dumps(
                    {"type": "session.open", "session_id": f"bf_{i}",
                     "template": "model_qa", "params": {"n": 1}}))
            await host.handle(json.dumps(
                {"type": "session.open", "session_id": "bf_over",
                 "template": "model_qa", "params": {"n": 1}}))
            assert [m for m in ws.sent
                    if m.get("type") == "error"], "满 cap 应拒绝"
            await host.handle(json.dumps(
                {"type": "session.close", "session_id": "bf_0"}))
            await host.handle(json.dumps(
                {"type": "session.open", "session_id": "bf_over",
                 "template": "model_qa", "params": {"n": 1}}))
            assert "bf_over" in srv_mod.REGISTRY, "关锅后新开应成功"
            assert any(m.get("session_id") == "bf_over"
                       and m["type"] == "frame.initial" for m in ws.sent)
        finally:
            srv_mod.REGISTRY_CAP = old_cap
    asyncio.run(run())


# ---------------------------------------------------------------- M48 fanout seq 空间 + emit 让出

def test_resume_does_not_rewind_seq_for_online_viewer():
    """M48：co-viewer resume 不得把在线 viewer 的 seq 空间倒退。

    旧 snapshot_frame 把 per-session seq 归零——单 viewer 时代无害
    （resume 的就是断连重连的自己），fanout 下另一个 co-viewer resume
    时，一直在线的 viewer 会看到 seq 回卷重放（1..k 之后又来 1,2,…），
    客户端 seq 防护把后续帧全当过期丢掉。快照 initial 应带当前权威 seq，
    后续 patch 从该值连续续流。
    """
    import server.server as srv_mod   # reload 后顶层 REGISTRY 指旧 dict
    async def run():
        ws1 = FakeWS()
        host1 = Host(FakeModel(), ws1)
        await _open(host1, "dir_inventory", {"path": "proto"})
        await asyncio.sleep(0.05)                    # 剧本跑完，seq>0
        assert srv_mod.REGISTRY["s1"].session.seq > 0

        # co-viewer resume（在线 viewer ws1 全程不断）
        ws2 = FakeWS()
        host2 = Host(FakeModel(), ws2)
        await host2.handle(json.dumps({"type": "session.resume",
                                       "session_id": "s1"}))
        init = [m for m in ws2.sent if m.get("type") == "frame.initial"]
        assert init and init[0]["seq"] == srv_mod.REGISTRY["s1"].session.seq

        # resume 之后的 patch 对两个 viewer 都是同一条帧（seq 连续推进）
        await host1._safe_emit("s1", [{"op": "add", "parent": "root",
                                       "index": 0,
                                       "node": {"type": "text", "id": "r9",
                                                "props": {"text": "x"}}}])
        expect = srv_mod.REGISTRY["s1"].session.seq
        for ws in (ws1, ws2):
            seqs = [m["seq"] for m in ws.frames("frame.patch")
                    if m["seq"] > init[0]["seq"]]
            assert seqs == [expect], f"seq 应连续推进到 {expect}，得 {seqs}"
    asyncio.run(run())


def test_safe_emit_yields_between_frames():
    """M48：emit 之间要让出事件循环——模板同步段 + 连续 emit 会独占循环。

    FakeWS.send 无 I/O 即时返回，await 它不是真 yield：旧代码里剧本
    协程可以连发几十帧不让出，期间其他连接的握手/交互/心跳全部冻结
    （一个 30000 行目录锅实测独占 ~5s）。_safe_emit 每 emit 前
    sleep(0)，其他协程至少能在相邻两帧之间被调度。
    """
    import server.server as srv_mod   # reload 后顶层 REGISTRY 指旧 dict
    async def run():
        ws = FakeWS()
        host = Host(FakeModel(), ws)
        await _open(host, "dir_inventory", {"path": "proto"})
        srv_mod.REGISTRY["s1"].task.cancel()         # 真剧本让路

        seen_at: list[int] = []                       # probe 被调度时的帧数

        async def probe() -> None:
            seen_at.append(len(ws.sent))

        t = asyncio.create_task(probe())
        for _ in range(50):
            await host._safe_emit("s1", [{"op": "add", "parent": "root",
                                          "index": 0,
                                          "node": {"type": "text",
                                                   "id": "m48",
                                                   "props": {"text": "x"}}}])
        # 循环全部结束前 probe 必须被调度过（帧数 < 50）——
        # 旧代码 probe 只能在循环后（== 50）跑，即活锁
        assert seen_at and seen_at[0] < 50, \
            f"emit 循环未让出事件循环（probe 于第 {seen_at} 帧后才跑）"
        await t
    asyncio.run(run())


# ---------------------------------------------------------------- M49 流式渐进 patch

def test_extract_stream_slots_truncation_matrix():
    """截断 JSON 的渐进提取：元素完成边界出值、未闭合给近似显示。"""
    from server.intent import extract_stream_slots as ess
    full = ('{"points": ["要点甲", "要点乙"], '
            '"conclusion": "一句话结论", "risks": ["风险一"]}')
    # 逐字符截断的全矩阵：不抛异常，且结果单调增长
    seen_points: list[int] = []
    for i in range(1, len(full)):
        r = ess(full[:i])
        assert isinstance(r, dict)
        seen_points.append(len(r.get("points") or []))
        if seen_points[:-1]:
            assert seen_points[-1] >= seen_points[-2]   # 元素数单调不减
    assert ess(full) == {"points": ["要点甲", "要点乙"],
                         "conclusion": "一句话结论",
                         "risks": ["风险一"]}
    # 转义与悬空转义
    assert ess('{"conclusion": "a\\"b')["conclusion"] == 'a"b'  # 近似反转义
    assert ess('{"conclusion": "a\\')["conclusion"] == "a"  # 悬空反斜杠截断
    buf = '{"points": ["x\\'
    assert ess(buf) == {"points": []}   # 转义未完不产出
    # 非 str / 无结构
    assert ess(None) == {} and ess("废话") == {} and ess("") == {}


def test_text_summary_streams_progressively():
    """流式渐进：points 逐条 add、conclusion 打字机 replace——
    中途就有内容 patch（不是憋到最后一次性出全量）。"""
    canned = ('{"points": ["第一点比较长长长长长长长长长长长", '
              '"第二点也比较长长长长长长长长长长长"], '
              '"conclusion": "一句话结论也在慢慢生长", "risks": []}')

    class ChunkyModel:
        """3 字符一块流式吐（模拟真模型 delta）。"""
        def __init__(self):
            self.calls = 0
        async def chat_stream(self, messages, max_tokens=256,
                              temperature=0.3):
            self.calls += 1
            for i in range(0, len(canned), 3):
                await asyncio.sleep(0)          # 让 emit 有机会穿插
                yield canned[i:i + 3]

    async def run():
        ws = FakeWS()
        host = Host(ChunkyModel(), ws)
        await _open(host, "text_summary")
        await asyncio.sleep(0.2)
        patches = ws.frames("frame.patch")
        # 渐进性：patch 明显多于「开场 pg + 终局」两条——中途就有内容
        assert len(patches) > 4, f"应有中途渐进 patch，只得 {len(patches)}"
        content_ops = [op for p in patches for op in p["ops"]
                       if op["op"] in ("add", "replace")
                       and op["node"].get("id", "").startswith("txt_")]
        assert any(op["node"]["id"].startswith("txt_points_")
                   for op in content_ops)
        assert any(op["node"]["id"] == "txt_conclusion_0"
                   for op in content_ops), "conclusion 应打字机式更新"
        # 终局树与一次性语义一致
        tree = host.sessions["s1"].tree
        texts = _texts(tree)
        assert "第一点比较长长长长长长长长长长长" in texts
        assert "一句话结论也在慢慢生长" in texts
        pg = [c for c in tree["children"] if c["id"] == "pg"][0]
        assert pg["props"]["value"] == 1.0
        assert "skel_points" not in _all_ids(tree)
        # seq 全程连续（渐进 patch 不乱序）
        assert [p["seq"] for p in patches] == list(
            range(1, len(patches) + 1))
    asyncio.run(run())


def test_model_qa_streams_typewriter():
    """M50：model_qa 流式打字机——atxt 渐进 replace（不是憋完整答案
    一次性出），badge 终态 OK、pg 满格、seq 连续。"""

    class ChunkyStreamModel:
        def __init__(self):
            self.calls = 0

        async def chat_stream(self, messages, max_tokens=120,
                              temperature=0.3):
            self.calls += 1
            ans = "这是一个会慢慢流出来的答案内容"
            for i in range(0, len(ans), 2):
                await asyncio.sleep(0)      # 让 emit 有机会穿插
                yield ans[i:i + 2]

    async def run():
        ws = FakeWS()
        host = Host(ChunkyStreamModel(), ws)
        await _open(host, "model_qa", {"n": 1})
        await asyncio.sleep(0.15)
        patches = ws.frames("frame.patch")
        # 渐进性：atxt_0 被多次 replace（打字机），远多于终态 1 次
        atxt_replaces = [
            op for p in patches for op in p["ops"]
            if op["op"] == "replace"
            and op["node"].get("id") == "atxt_0"]
        assert len(atxt_replaces) > 3, \
            f"atxt 应打字机式多次 replace，只得 {len(atxt_replaces)}"
        # 文本单调生长（不回退）
        texts = [op["node"]["props"]["text"] for op in atxt_replaces]
        assert all(len(b) >= len(a) for a, b in zip(texts, texts[1:]))
        # 终态树与一次性语义一致
        tree = host.sessions["s1"].tree
        badge = [n for n in _walk(tree) if n["id"] == "abadge_0"][0]
        assert badge["props"]["text"] == "OK"
        assert badge["props"]["tone"] == "ok"
        atxt = [n for n in _walk(tree) if n["id"] == "atxt_0"][0]
        assert atxt["props"]["text"] == "这是一个会慢慢流出来的答案内容"
        pg = [c for c in tree["children"] if c["id"] == "pg"][0]
        assert pg["props"]["value"] == 1.0
        assert [p["seq"] for p in patches] == list(
            range(1, len(patches) + 1))
    asyncio.run(run())


def test_model_qa_stop_mid_stream():
    """M50：停止键在 delta 粒度打断——不等整题生成完（旧代码整题
    等完才发现 stop），部分答案已显示、badge「已停」、后续题不开。"""

    class SlowStreamModel:
        def __init__(self):
            self.consumed = 0          # 剧本真实吃掉的块数（delta 粒度证据）

        async def chat_stream(self, messages, max_tokens=120,
                              temperature=0.3):
            for k in range(10):
                await asyncio.sleep(0.05)
                yield f"第{k}块内容"
                self.consumed += 1      # 只有 async for 再要下一块才递增

    async def run():
        import time
        ws = FakeWS()
        model = SlowStreamModel()
        host = Host(model, ws)
        await _open(host, "model_qa", {"n": 3})
        await asyncio.sleep(0.12)       # 吃到 ~2 块
        t_stop = time.monotonic()
        await host.handle(json.dumps(
            {"type": "interaction", "session_id": "s1",
             "node_id": "btn_stop", "event": "tap", "value": None}))
        await asyncio.sleep(0.2)
        t_done = time.monotonic()
        tree = host.sessions["s1"].tree
        # badge 变「已停」（不是 OK——OK 意味着等完了整题）
        badge = [n for n in _walk(tree) if n["id"] == "abadge_0"][0]
        assert badge["props"]["text"] == "已停"
        assert badge["props"]["tone"] == "info"
        # delta 粒度：10 块只吃了一小部分（题级打断会吃完 10 块）
        assert model.consumed < 5, \
            f"应在 delta 粒度打断，却吃了 {model.consumed} 块"
        # 部分答案已显示（非空、非完整 10 块拼接）
        atxt = [n for n in _walk(tree) if n["id"] == "atxt_0"][0]
        assert atxt["props"]["text"] and \
            atxt["props"]["text"] != "第0块内容第1块内容第2块内容第3块内容第4块内容第5块内容第6块内容第7块内容第8块内容第9块内容"
        # 后续题没开（第 2 题骨架还在）
        assert "skel_q_1" in _all_ids(tree)
        # 停止生效及时（整题要 0.5s；打断等待 < 0.5s 内完成终态）
        assert t_done - t_stop < 0.45, \
            f"停止延迟 {t_done - t_stop:.2f}s，应 delta 粒度而非题级"
        # 停止后不再有新 patch
        n_patches = len(ws.frames("frame.patch"))
        await asyncio.sleep(0.15)
        assert len(ws.frames("frame.patch")) == n_patches
    asyncio.run(run())


def test_chat_stream_parses_sse():
    """chat_stream 的 SSE 解析：keepalive 行跳过、data: 前缀剥离、
    usage 记账、[DONE] 结束。"""
    from server.modelclient import ModelClient
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class SSEModel(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = (b': keepalive 1/2\n\n'
                    b'data: {"choices":[{"delta":{"content":"{\\""}}]}\n\n'
                    b': keepalive 2/2\n\n'
                    b'data: {"choices":[{"delta":{"content":"a\\""}}],'
                    b'"usage":{"prompt_tokens":11,"completion_tokens":7}}\n\n'
                    b'data: [DONE]\n\n')
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SSEModel)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    async def run():
        mc = ModelClient(base_url=f"http://localhost:{port}")
        chunks = [c async for c in mc.chat_stream(
            [{"role": "user", "content": "hi"}])]
        assert chunks == ['{"', 'a"']
        assert mc.stats["calls"] == 1
        assert mc.stats["prompt_tokens"] == 11
        assert mc.stats["completion_tokens"] == 7
        assert len(mc.stats["ttfts"]) == 1
    asyncio.run(run())
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- M51 failover

def _mk_openai_server(answer: str, alive: list[bool]):
    """可控开关的 OpenAI 兼容假端点：alive[0]=False 时统一 500。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    gets = [0]     # /v1/models 探活计数（M52 断言用）

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            # M52 健康探针打的轻量端点；与 chat 同受 alive 开关
            gets[0] += 1
            if not alive[0]:
                self.send_response(500)
                self.end_headers()
                return
            body = json.dumps({"data": []}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(
                int(self.headers.get("Content-Length", 0)))
            try:
                stream = bool(json.loads(raw or b"{}").get("stream"))
            except (json.JSONDecodeError, ValueError):
                stream = False
            if not alive[0]:
                self.send_response(500)
                self.end_headers()
                return
            if stream:      # M50/M51：chat_stream 请求按 SSE 分块回
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                d1 = json.dumps({"choices": [{"delta": {"content": answer}}]})
                d2 = json.dumps({"choices": [{"delta": {}}],
                                 "usage": {"prompt_tokens": 10,
                                           "completion_tokens": 8}})
                self.wfile.write(("data: " + d1 + "\n\n").encode())
                self.wfile.write(("data: " + d2 + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            body = json.dumps({
                "choices": [{"message": {"content": answer}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.gets = gets
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_model_client_multi_endpoint_parse():
    from server.modelclient import ModelClient
    mc = ModelClient(base_url="http://localhost:8800")
    assert mc.endpoints == ["http://localhost:8800"]
    mc = ModelClient(base_url=" http://a.localhost:1 , http://127.0.0.1:2 ,,")
    assert mc.endpoints == ["http://a.localhost:1", "http://127.0.0.1:2"]
    with pytest.raises(Exception):
        ModelClient(base_url="http://evil.example.com")
    with pytest.raises(Exception):
        ModelClient(base_url=",,,")


def test_model_client_failover_full():
    """主挂 → chat/chat_stream 都切备用；备用稳；全挂抛；回切主。"""
    from server.modelclient import ModelClient
    main_alive, back_alive = [True], [True]
    main_srv = _mk_openai_server("MAIN", main_alive)
    back_srv = _mk_openai_server("BACKUP", back_alive)
    main, back = (f"http://localhost:{s.server_address[1]}"
                  for s in (main_srv, back_srv))

    async def run():
        mc = ModelClient(base_url=f"{main},{back}", fallback_after=2)
        # 正常：主服务
        assert await mc.chat([{"role": "user", "content": "q"}]) == "MAIN"
        assert [c async for c in mc.chat_stream(
            [{"role": "user", "content": "q"}])] == ["MAIN"]

        # 主挂：两个接口都切备用（0 chunk 的流可安全切）
        main_alive[0] = False
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
        assert mc.stats["failovers"] >= 1
        assert [c async for c in mc.chat_stream(
            [{"role": "user", "content": "q"}])] == ["BACKUP"]

        # 备用连续成功 fallback_after 次后试探回主——主还挂着，
        # 再切回备用（每次回切失败只多一次快速失败的尝试）
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
        assert mc.stats["fallbacks"] >= 1     # 已试探回切过
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"

        # 主复活：有限次内回切成功（active 可能停在 fallback 试探位
        # 直接命中主，也可能在 backup 上——fallback_after 次成功后必回）
        main_alive[0] = True
        got = [await mc.chat([{"role": "user", "content": "q"}])
               for _ in range(4)]
        assert got[-1] == "MAIN"
        assert "MAIN" in got

        # 全挂：转一圈都失败才抛 ModelError，errors 按尝试次数累计
        calls_before = mc.stats["calls"]
        errs_before = mc.stats["errors"]
        main_alive[0] = False
        back_alive[0] = False
        with pytest.raises(Exception):
            await mc.chat([{"role": "user", "content": "q"}])
        assert mc.stats["errors"] >= errs_before + 2   # 两个端点各试一次
        assert mc.stats["calls"] == calls_before       # 失败不记 call
        back_alive[0] = True
        # 复活自愈：下一次调用直接成功
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
    asyncio.run(run())
    for s in (main_srv, back_srv):
        s.shutdown()
        s.server_close()


def test_model_client_stream_no_failover_after_first_chunk(monkeypatch):
    """已 yield 过 chunk 的流挂掉不再切端点（重开会重复 emit 内容）。

    直接 mock _stream_sync 注入「先 yield 一个 chunk 再挂」的流——
    本测试的对象是 chat_stream 的切换决策层（半截流不 failover），
    网络层断流的真实性由探针覆盖（真实 TCP 断连在 macOS 下被
    http.client 迭代器当正常 EOF，注入不稳定）。"""
    from server.modelclient import ModelClient
    mc = ModelClient(
        base_url="http://localhost:8801,http://localhost:8802")

    seen_urls = []

    def fake_stream(body, url):
        seen_urls.append(url)
        yield "AB"
        raise OSError("half-way stream death")

    monkeypatch.setattr(mc, "_stream_stream_sync_unused", None, raising=False)
    monkeypatch.setattr(mc, "_stream_sync", fake_stream)

    async def run():
        chunks = []
        with pytest.raises(Exception):
            async for c in mc.chat_stream([{"role": "user", "content": "q"}]):
                chunks.append(c)
        assert chunks == ["AB"]         # 已出的内容保住了
        assert seen_urls == ["http://localhost:8801"]   # 没切端点重试
        # active 移位允许（端点可能真挂了，下次调用走备用）——
        # 「不切换」的语义是这条流不再换端点重开（避免重复 emit）
        assert mc.stats["failovers"] == 1
        assert mc.stats["errors"] == 1
    asyncio.run(run())


def test_model_client_health_probe_disabled():
    """M52：health_interval=0（默认）或单端点时不起探活线程——
    既有部署行为完全不变（回归 47 步不设 env 也零影响）。"""
    from server.modelclient import ModelClient
    mc = ModelClient(base_url="http://localhost:8800,http://localhost:8801")
    assert mc._health_thread is None          # 默认 0 = 禁用
    mc2 = ModelClient(base_url="http://localhost:8800", health_interval=0.01)
    assert mc2._health_thread is None         # 单端点没有回切可言


def test_model_client_health_probe_only_off_active():
    """M52：active=主时探活静默（零请求零计数）；切到备用后探活只打
    主端点、失败只记 stats 不动 active。"""
    from server.modelclient import ModelClient
    main_alive, back_alive = [True], [True]
    main_srv = _mk_openai_server("MAIN", main_alive)
    back_srv = _mk_openai_server("BACKUP", back_alive)
    main, back = (f"http://localhost:{s.server_address[1]}"
                  for s in (main_srv, back_srv))

    async def run():
        mc = ModelClient(base_url=f"{main},{back}", fallback_after=50,
                         health_interval=0.05)
        # active 就是主：探活无目标，不打扰任何人
        await asyncio.sleep(0.25)
        assert main_srv.gets[0] == 0 and back_srv.gets[0] == 0
        assert mc.stats["probe_ok"] == 0 and mc.stats["probe_fail"] == 0

        # 主挂 → 真实流量切备 → 探活开始打主（还挂着，全是失败）
        main_alive[0] = False
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
        await asyncio.sleep(0.25)
        assert main_srv.gets[0] >= 2          # 探活在打主
        assert back_srv.gets[0] == 0          # 备用是 active，不探
        assert mc.stats["probe_fail"] >= 2    # 失败只记数
        assert mc._active == 1                # 不动 active（切走靠真实失败）
    asyncio.run(run())
    for s in (main_srv, back_srv):
        s.shutdown()
        s.server_close()


def test_model_client_health_probe_fallback():
    """M52 核心：主复活后**没有新流量**，探活线程攒满 fallback_after
    份证据自动回切——下一次调用直接落主（旧 M51 语义下没有流量就
    永远停在备用）。"""
    from server.modelclient import ModelClient
    main_alive, back_alive = [True], [True]
    main_srv = _mk_openai_server("MAIN", main_alive)
    back_srv = _mk_openai_server("BACKUP", back_alive)
    main, back = (f"http://localhost:{s.server_address[1]}"
                  for s in (main_srv, back_srv))

    async def run():
        mc = ModelClient(base_url=f"{main},{back}", fallback_after=3,
                         health_interval=0.05)
        assert await mc.chat([{"role": "user", "content": "q"}]) == "MAIN"
        # 主挂：真实流量切备用（_succ_on_backup=1）
        main_alive[0] = False
        assert await mc.chat([{"role": "user", "content": "q"}]) == "BACKUP"
        calls_at_switch = mc.stats["calls"]

        # 主复活 + 静默期：不发任何 chat，回切全靠探活线程
        main_alive[0] = True
        await asyncio.sleep(0.8)
        assert mc.stats["calls"] == calls_at_switch   # 真没发流量
        # 切备时已有 1 份证据，探活再攒 2 份（1+2=3）即回切；回切后
        # targets 清空停止探活，probe_ok 稳定在 fallback_after-1
        assert mc.stats["probe_ok"] >= 2
        assert mc._active == 0                         # 已回切到主
        assert await mc.chat([{"role": "user", "content": "q"}]) == "MAIN"
    asyncio.run(run())
    for s in (main_srv, back_srv):
        s.shutdown()
        s.server_close()


def test_ws_origin_gate():
    """M53 本地信任边界：Cross-Site WebSocket Hijacking 防御。

    起完整 host 子进程（随机端口）打 Origin 矩阵：
    - 无 Origin（原生 App/探针形状）→ 握手成功且能开锅；
    - 本机页面 Origin（localhost/127.0.0.1 任意端口）→ 放行；
    - 外部 Origin（http://evil.example.com）→ 握手 403 拒绝。
    """
    import socket
    import subprocess
    import websockets

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [".venv/bin/python", "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(port)),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
                time.sleep(0.2)

        async def run():
            url = f"ws://localhost:{port}/a2ui"
            # 1. 无 Origin（App/探针形状）：握手成功 + 开锅正常
            async with websockets.connect(url) as ws:
                await ws.send(json.dumps({
                    "type": "session.open", "session_id": "og_1",
                    "template": "text_summary", "params": {}}))
                f = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                assert f["type"] == "frame.initial"
            # 2. 本机页面 Origin：放行
            async with websockets.connect(
                    url, origin="http://localhost:3000") as ws:
                await ws.send(json.dumps({
                    "type": "session.open", "session_id": "og_2",
                    "template": "text_summary", "params": {}}))
                f = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                assert f["type"] == "frame.initial"
            async with websockets.connect(
                    url, origin="http://127.0.0.1:5173") as ws:
                pass
            # 3. 外部 Origin：握手 403 拒绝（连接根本建立不起来）
            for evil in ("http://evil.example.com",
                         "https://attacker.test:8443",
                         "null"):
                with pytest.raises(Exception) as ei:
                    async with websockets.connect(url, origin=evil):
                        pass
                assert "403" in str(ei.value) or "Forbidden" in str(ei.value)
        asyncio.run(run())
    finally:
        proc.terminate()
        proc.wait(timeout=10)
