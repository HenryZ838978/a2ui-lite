"""host server 主入口：WebSocket :8900 + session 管理 + 模板剧本驱动。

跑法：.venv/bin/python -m server.server  （或 nohup 后台，日志写 logs/host_server.log）
铁律：服务端不被模型阻塞 —— initial 帧（骨架）同步发，模型调用在 asyncio 任务里，
结果到位再 patch。
M4：session 断连不清（注册表跨连接存活），客户端可 session.resume 重连恢复。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from proto.a2ui import valid_interaction, valid_session_msg  # noqa: E402

from server.modelclient import ModelClient, ModelError  # noqa: E402
from server.session import Session, new_session_id  # noqa: E402
from server.templates import TEMPLATES, Ctx, Template  # noqa: E402

log = logging.getLogger("a2ui.host")

# 端口/模型端点可配（故障演练起隔离实例用；ModelClient 仍强制 localhost）
HOST, PORT = "127.0.0.1", int(os.environ.get("A2UI_PORT", "8900"))

# 断连后 session 的存活时长（秒）：期间客户端可 session.resume 重连恢复
DETACH_TTL = float(os.environ.get("A2UI_DETACH_TTL", "600"))
# 注册表护栏（M46：env 可配，默认 300）：两道防线——
#   1. 准入门：满 cap 后新 session.open 拒绝（server_busy）；
#   2. sweeper 兜底：多连接 on_open 并发竞态可能让 registry 短暂超 cap
#      （检查与注册之间隔着可阻塞的握手 send），超限按 detach 最早回收。
REGISTRY_CAP = int(os.environ.get("A2UI_REGISTRY_CAP", "300"))
# fanout 单连接发送超时（秒）：客户端背压（不读帧）超过此时长就断开它——
# fanout 是串行 await，一个挂死的消费者会饿死同 session 的其他连接
SEND_TIMEOUT = float(os.environ.get("A2UI_SEND_TIMEOUT", "5"))


class LiveSession:
    """跨连接存活的 session：树 + 剧本 + 当前挂着的连接们。"""

    def __init__(self, session: Session, template: Template):
        self.session = session
        self.template = template
        self.task: asyncio.Task | None = None
        self.hosts: set["Host"] = set()
        self.detached_at: float | None = None
        # tab 切后台：剧本在 emit 点挂起（patch 停产、树停长、seq 冻结）
        self.paused = False
        self.unpause_event: asyncio.Event | None = None


# 全局注册表：session id → LiveSession（进程内跨连接存活）
REGISTRY: dict[str, LiveSession] = {}


def _degrade_ops(tree: dict | None, text: str) -> list[dict]:
    """模型不可用的降级 patch：找树里第一个 status/progress 节点，保 id 替换
    成 error 状态。不能硬编码节点 id——各模板的指示节点不一样（st/pg）。"""
    if not tree:
        return []

    def find(n: dict) -> dict | None:
        if n.get("type") in ("status", "progress"):
            return n
        for c in n.get("children", []):
            if (hit := find(c)):
                return hit
        return None

    hit = find(tree)
    if hit is None:
        return []
    return [{"op": "replace", "target": hit["id"],
             "node": {"type": "status", "id": hit["id"],
                      "props": {"state": "error", "text": text}}}]


class Host:
    """连接状态机。一个 WebSocket 连接可先后开多个 session（tab 切换）。"""

    def __init__(self, model: ModelClient, websocket):
        self.model = model
        self.ws = websocket
        self.sessions: dict[str, Session] = {}      # 本连接视角（与 REGISTRY 同对象）
        self.templates: dict[str, Template] = {}
        self.tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------ 消息收发

    async def send(self, msg: dict) -> None:
        text = json.dumps(msg, ensure_ascii=False)
        if len(text) > 900_000:
            # 客户端 WS 收帧上限 4MB，但接近就说明分批失守——日志里现形，
            # 而不是等客户端 1009 断连才发现
            log.warning("oversized frame %.0fKB sid=%s type=%s",
                        len(text) / 1024, msg.get("session_id"), msg.get("type"))
        await self.ws.send(text)

    async def _cut(self) -> None:
        """背压超时的连接：后台尽力优雅关闭（close_timeout 到点自动 abort
        transport），不阻塞 fanout。"""
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001  可能已经死了
            pass

    async def _handshake_send(self, sid: str, live: LiveSession | None,
                              *msgs: dict) -> bool:
        """on_open/on_resume/on_close 的握手帧（initial/ready/snapshot/ack）。

        慢消费者背压下裸 await self.send 会**无限期挂住 drain 消息循环**：
        M43 只保护了 fanout，这里挂住的是连接自己的消息处理——后续
        interaction/close/pause 全被冻结，且 on_open 挂在 ready 上时剧本
        任务根本没起来（session 注册了但永远不产帧，resume 只能拿到骨架；
        M44 回归 round 2 实测：洪水把缓冲灌满后开锅，qa 锅僵死）。超时走
        M43 同款处置：断开连接 + detach（客户端重连走 session.resume
        自愈）；返回 False 表示连接已废，调用方跳过剩余握手帧。
        """
        for msg in msgs:
            try:
                await asyncio.wait_for(self.send(msg), SEND_TIMEOUT)
            except (asyncio.TimeoutError, TimeoutError):
                log.warning("slow consumer cut off sid=%s "
                            "(handshake send >%.0fs)", sid, SEND_TIMEOUT)
                asyncio.create_task(self._cut())
                if live is not None:
                    self._detach(self, live)
                return False
            except Exception:  # noqa: BLE001  死连接：摘掉即可
                if live is not None:
                    self._detach(self, live)
                return False
        return True

    async def handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            log.warning("bad json from client, dropped")
            return
        if not isinstance(msg, dict):
            # 合法 JSON 但不是对象（数组/数字/…）——坏消息只丢自己，
            # 不能让 .get 崩掉整条连接（连接上其他活跃 session 陪葬）
            log.warning("non-object json from client, dropped")
            return
        mtype = msg.get("type")
        if mtype == "session.open":
            await self.on_open(msg)
        elif mtype == "session.resume":
            await self.on_resume(msg)
        elif mtype == "session.close":
            await self.on_close(msg)
        elif mtype == "session.pause":
            await self.on_pause(msg, paused=True)
        elif mtype == "session.unpause":
            await self.on_pause(msg, paused=False)
        elif mtype == "interaction":
            await self.on_interaction(msg)
        else:
            log.warning("unknown message type %r", mtype)

    # ------------------------------------------------ session 生命周期

    async def on_open(self, msg: dict) -> None:
        template_id = msg.get("template")
        if template_id not in TEMPLATES:
            await self.send({"type": "error", "code": "unknown_template",
                             "detail": str(template_id)})
            return
        sid = msg.get("session_id") or new_session_id()
        # 多客户端交叉防护：sid 已被别的连接占用时拒绝，而不是覆盖——
        # 覆盖会让旧剧本任务继续跑、旧 emit 打进新 LiveSession 的 seq
        # （两个剧本交错污染一棵树）。同一 sid 的合法多连接路径是
        # session.resume（fanout，两个客户端都收帧）。
        existing = REGISTRY.get(sid)
        if existing is not None and not existing.session.closed:
            await self.send({"type": "error", "code": "session_exists",
                             "detail": str(sid)})
            return
        # M46 准入门：满 cap 后拒绝新开锅。此前活跃 session 不计入踢除
        # （sweeper 只回收 detach 的），单连接可以无限开——无人值守长跑
        # 下 registry 无界增长。拒绝而不是「踢别人腾位置」：活跃锅是
        # 客户端正在看的，踢了丢真实工作；客户端收到 server_busy 可
        # 稍后重试。existing 存活时上面已拒，走到这里的都是新锅。
        if len(REGISTRY) >= REGISTRY_CAP:
            log.warning("server_busy: registry full (%d/%d), "
                        "rejecting open sid=%s", len(REGISTRY),
                        REGISTRY_CAP, sid)
            # detail=当前占用数（供客户端决策）；session_id=被拒的锅
            # （FrameError 只有 code/detail，客户端开锅簿记靠它对号）
            await self.send({"type": "error", "code": "server_busy",
                             "detail": str(len(REGISTRY)),
                             "session_id": sid})
            return
        params = msg.get("params") or {}
        tpl = TEMPLATES[template_id]()
        session = Session(sid, template_id, params)
        self._register(sid, session, tpl)
        # 骨架先行：initial 帧同步发，不等模型。握手帧走超时保护：连接
        # 挂了也要把剧本任务起起来（session 已注册，树继续长，resume 可
        # 恢复）——不能让 on_open 挂在 send 上把整个 drain 冻结
        await self._handshake_send(
            sid, REGISTRY[sid],
            session.open_frame(tpl.initial_tree(params)),
            {"type": "session.ready", "session_id": sid,
             "template": template_id, "title": tpl.title,
             "needs_model": tpl.needs_model})
        # 剧本在后台任务里跑，不阻塞消息循环
        ctx = Ctx(self._make_emit(sid), self.model)
        REGISTRY[sid].task = asyncio.create_task(
            self._run_script(sid, tpl, ctx, params))

    async def on_resume(self, msg: dict) -> None:
        """重连恢复：当前权威树回放为新的 frame.initial，seq 归零续流。"""
        sid = msg.get("session_id")
        live = REGISTRY.get(sid)
        if live is None or live.session.tree is None or live.session.closed:
            await self.send({"type": "error", "code": "unknown_session",
                             "detail": str(sid)})
            return
        live.hosts.add(self)
        live.detached_at = None
        self.sessions[sid] = live.session
        self.templates[sid] = live.template
        # 快照可能很大（慢客户端刚 resume 又立刻挂死会阻塞 drain）——
        # 握手帧同样走超时保护
        await self._handshake_send(
            sid, live, live.session.snapshot_frame(),
            {"type": "session.ready", "session_id": sid,
             "template": live.session.template_id,
             "title": live.template.title,
             "needs_model": live.template.needs_model,
             "resumed": True})

    def _register(self, sid: str, session: Session, tpl: Template) -> None:
        live = LiveSession(session, tpl)
        live.hosts.add(self)
        REGISTRY[sid] = live
        self.sessions[sid] = session
        self.templates[sid] = tpl

    async def _run_script(self, sid: str, tpl: Template, ctx: Ctx,
                          params: dict) -> None:
        try:
            await tpl.run(ctx, params)
        except ModelError as e:
            log.warning("session %s model error: %s", sid, e)
            live = REGISTRY.get(sid)
            tree = live.session.tree if live else None
            await self._safe_emit(sid, _degrade_ops(tree, f"模型不可用: {e}"))
        except Exception:  # noqa: BLE001
            log.exception("session %s script crashed", sid)

    def _make_emit(self, sid: str):
        async def emit(ops: list[dict]) -> None:
            await self._safe_emit(sid, ops)
        return emit

    async def _safe_emit(self, sid: str, ops: list[dict],
                         respect_pause: bool = True) -> None:
        """patch 永远应用到权威树（断连也在长）；只发给当前挂着的连接。

        paused（tab 切后台）：在 emit 点挂起剧本协程——不生产 patch、权威树
        停长、seq 冻结。unpause 后从这里继续，原 seq 连续续流。
        模型调用等非 emit 段不会立刻停（已发出的请求让它跑完，下一个 emit 挂起）。

        respect_pause=False（交互路径）：用户主动操作不受剧本暂停约束——
        交互走 drain 消息循环，挂起它会连 session.unpause 一起卡死（死锁），
        且「暂停的是剧本，不是用户」：停止/确认必须立即反馈。
        """
        live = REGISTRY.get(sid)
        if live is None or live.session.closed:
            return
        # 让出事件循环：模板剧本的同步段（建树/stat/构造 ops）会连续执行
        # 多个 emit 而不真正 yield——send 未背压时不含 I/O 等待，实测一个
        # 30000 行目录锅独占循环 ~5s，期间其他连接的握手/交互/心跳全冻结
        # （M48 探针实测：慢 viewer 在建树期连 WS 握手都完不成）。每个
        # emit 前让一拍，把最坏阻塞压到单 chunk（~0.4s）。
        await asyncio.sleep(0)
        while respect_pause and live.paused:
            await live.unpause_event.wait()
        frame = live.session.patch_frame(ops)
        if frame is None:
            return
        for host in list(live.hosts):
            try:
                await asyncio.wait_for(host.send(frame), SEND_TIMEOUT)
            except (asyncio.TimeoutError, TimeoutError):
                # 慢消费者：背压超过 SEND_TIMEOUT 还没写完。必须断开连接
                # 而不是只 detach——连接不断，客户端永远不知道自己被摘除，
                # interaction 会静默丢失（比阻塞更糟）。断开后它走既有
                # session.resume 自愈路径；剧本继续，权威树已在
                # patch_frame 推进，不丢内容。
                log.warning("slow consumer cut off sid=%s (send >%.0fs)",
                            sid, SEND_TIMEOUT)
                asyncio.create_task(host._cut())
                self._detach(host, live)
            except Exception:  # noqa: BLE001  死连接：摘掉即可
                self._detach(host, live)

    async def on_pause(self, msg: dict, paused: bool) -> None:
        if not valid_session_msg(msg):
            await self.send({"type": "error", "code": "bad_session_msg"})
            return
        sid = msg.get("session_id")
        live = REGISTRY.get(sid)
        if live is None or live.session.closed:
            await self.send({"type": "error", "code": "unknown_session",
                             "detail": str(sid)})
            return
        live.paused = paused
        if paused:
            if live.unpause_event is None:
                live.unpause_event = asyncio.Event()
            else:
                live.unpause_event.clear()
        elif live.unpause_event is not None:
            live.unpause_event.set()
        log.info("session %s %s", sid, "paused" if paused else "unpaused")

    @staticmethod
    def _detach(host: "Host", live: LiveSession) -> None:
        live.hosts.discard(host)
        if not live.hosts and live.detached_at is None:
            live.detached_at = time.monotonic()
            log.info("session %s detached (TTL %.0fs)", live.session.id,
                     DETACH_TTL)

    async def on_close(self, msg: dict) -> None:
        sid = msg.get("session_id")
        live = REGISTRY.pop(sid, None)
        self.sessions.pop(sid, None)
        self.templates.pop(sid, None)
        self.tasks.pop(sid, None)
        if live and live.task:
            live.task.cancel()
        if live and not live.session.closed:
            await self._handshake_send(sid, None, live.session.close())

    async def on_interaction(self, msg: dict) -> None:
        if not valid_interaction(msg):
            await self.send({"type": "error", "code": "bad_interaction"})
            return
        sid = msg["session_id"]
        live = REGISTRY.get(sid)
        if live is None:
            log.warning("interaction for unknown session %r", sid)
            await self.send({"type": "error", "code": "unknown_session",
                             "detail": sid})
            return
        log.info("interaction sid=%s node=%s event=%s", sid,
                 msg.get("node_id"), msg.get("event"))
        ops = live.template.on_interaction(
            Ctx(self._make_emit(sid), self.model), msg)
        # 交互穿透 pause：用户主动操作即时反馈（挂起会把 drain 连 unpause
        # 一起卡死——单测 test_interaction_during_pause_does_not_block_unpause）
        await self._safe_emit(sid, ops, respect_pause=False)

    async def drain(self) -> None:
        try:
            async for raw in self.ws:
                await self.handle(raw)
        finally:
            # M4：断连不清 session——剧本继续跑、树继续长，等 resume 或 TTL 过期
            for live in REGISTRY.values():
                if self in live.hosts:
                    self._detach(self, live)
            self.tasks.clear()


async def _sweep_detached() -> None:
    """周期回收：断连超过 DETACH_TTL 的 session 才真死。

    上限护栏：REGISTRY 是无人值守长跑进程，App 反复起灭（每次 autotest 开新
    随机 id）会累积。M46 后新 open 有准入门（满 cap 拒绝），这里的超限
    回收降级为并发竞态的兜底（多连接 on_open 在检查与注册之间隔着可阻塞
    的握手 send，可能短暂超 cap）。
    """
    while True:
        await asyncio.sleep(30)
        now = time.monotonic()
        for sid, live in list(REGISTRY.items()):
            if (not live.hosts and live.detached_at is not None
                    and now - live.detached_at > DETACH_TTL):
                if live.task:
                    live.task.cancel()
                del REGISTRY[sid]
                log.info("session %s expired after detach", sid)
        if len(REGISTRY) > REGISTRY_CAP:
            victims = sorted(
                ((l.detached_at, s) for s, l in REGISTRY.items()
                 if not l.hosts),
                key=lambda x: x[0] or 0)[:len(REGISTRY) - REGISTRY_CAP]
            for _, sid in victims:
                if REGISTRY[sid].task:
                    REGISTRY[sid].task.cancel()
                del REGISTRY[sid]
                log.warning("session %s evicted (registry cap)", sid)
        log.info("registry size=%d", len(REGISTRY))


def make_model_client() -> ModelClient:
    """从 env 构造模型客户端（端口/端点/超时可配，仍强制 localhost）。
    抽成函数是为了单测 env 解析（A2UI_MODEL_TIMEOUT）。"""
    return ModelClient(
        base_url=os.environ.get("A2UI_MODEL_URL", "http://localhost:8800"),
        timeout=float(os.environ.get("A2UI_MODEL_TIMEOUT", "120")),
        # M51：备用端点连续成功 N 次后试探回切主端点（探针可配小值）
        fallback_after=int(os.environ.get("A2UI_FAILBACK_AFTER", "20")),
        # M52：后台健康探针周期秒（0=禁用；多端点才起线程）——主复活
        # 后无需真实流量介入即可回切
        health_interval=float(os.environ.get("A2UI_HEALTH_INTERVAL", "0")))


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from websockets.asyncio.server import serve

    model = make_model_client()
    log.info("host server on ws://%s:%d/a2ui, model=%s",
             HOST, PORT, model.model)
    asyncio.create_task(_sweep_detached())

    async def handler(ws) -> None:
        peer = ws.remote_address
        log.info("client connected %s", peer)
        host = Host(model, ws)
        try:
            await host.drain()
        except Exception:  # noqa: BLE001
            log.exception("connection error")
        finally:
            log.info("client gone %s", peer)

    # M53 本地信任边界：Origin 校验防跨站 WebSocket 劫持（恶意网页
    # 直连 ws://localhost 开锅/交互）。原生 App（URLSessionWebSocketTask）
    # 与探针客户端不发 Origin → None 在允许列表；本机页面 Origin 放行，
    # 其他一律握手 403。监听仍仅 localhost（铁律不动）。
    origin_ok = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")
    async with serve(handler, HOST, PORT, origins=[origin_ok, None]):
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    asyncio.run(main())
