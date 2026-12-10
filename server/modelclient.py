"""localhost OpenAI-compatible 模型客户端。

铁律：只打 localhost；服务端不许被模型阻塞（模板剧本先行，模型结果异步补丁）。
M51：多端点故障切换——A2UI_MODEL_URL 支持逗号分隔（主,备1,备2…），
当前端点连接级/HTTP 级失败自动切下一个，全挂才抛 ModelError；备用连续
成功 fallback_after 次后试探回切主端点（主恢复后不必等备用也挂）。
M52：后台健康探针——health_interval>0 时 daemon 线程周期性轻探非
active 端点（GET /v1/models），探活成功视同该端点一次成功证据，
主复活后无需真实流量介入即可累计回切。
"""
from __future__ import annotations

import asyncio
import os
import json
import threading
import time
import urllib.request
from typing import Any


class ModelError(Exception):
    pass


class ModelClient:
    """阻塞 HTTP 在线程池里跑，async 接口不阻塞事件循环。

    端点切换语义：
    - 每次调用从 active 端点开始顺序尝试一圈，第一个成功即返回；
    - 任何失败（连接拒绝/超时/5xx/坏响应）记一次 stats["errors"] 并
      切到下一端点；转一圈全失败才把最后的 ModelError 抛给调用方；
    - 成功后 active 记为成功端点；在备用端点上连续成功 fallback_after
      次后 active 试探性重置回 0（主端点若还挂着，下一次调用会再切走，
      代价只是一次快速失败的尝试）；
    - chat_stream 只在**尚未 yield 任何 chunk** 时切换——半截流失败
      直接抛（重开会把已 emit 的内容重复拼给模板，见 M51 docstring）。
    - M52 health_interval>0 时后台 daemon 线程每 interval 秒轻探
      非 active 端点（GET /v1/models）：探活成功视同该端点一次成功，
      与真实流量共用 fallback_after 计数——主复活后即使没有新流量，
      几个探活周期内也会自动试探回切。探活失败只记 stats 不动状态。
    """

    def __init__(self, base_url: str | list[str] = "http://localhost:8800",
                 model: str = os.environ.get("A2UI_MODEL_ID", "Qwen3-4B-4bit"),
                 timeout: float = 120.0,
                 fallback_after: int = 20,
                 health_interval: float = 0.0):
        raw = ([base_url] if isinstance(base_url, (list, tuple))
               else base_url.split(","))
        self.endpoints: list[str] = []
        for u in raw:
            u = (u or "").strip().rstrip("/")
            if not u:
                continue
            if ("://" not in u or ("localhost" not in u
                                  and "127.0.0.1" not in u)):
                raise ModelError(f"refusing non-localhost model endpoint: {u}")
            self.endpoints.append(u)
        if not self.endpoints:
            raise ModelError("no model endpoint configured")
        self.model = model
        self.timeout = timeout
        self.fallback_after = fallback_after
        self.health_interval = health_interval
        self._active = 0
        self._succ_on_backup = 0
        # 探活线程与 to_thread 的真实调用并发读写 active/计数 → 锁保护
        self._lock = threading.Lock()
        self.stats = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                      "errors": 0, "ttfts": [], "failovers": 0,
                      "fallbacks": 0, "probe_ok": 0, "probe_fail": 0,
                      "active_endpoint": f"1/{len(self.endpoints)}"}
        self._health_thread: threading.Thread | None = None
        if health_interval > 0 and len(self.endpoints) > 1:
            self._health_thread = threading.Thread(
                target=self._health_loop, daemon=True, name="model-health")
            self._health_thread.start()

    # ------------------------------------------------------------ failover
    def _endpoint_order(self) -> list[str]:
        with self._lock:
            n = len(self.endpoints)
            return [self.endpoints[(self._active + k) % n]
                    for k in range(n)]

    def _sync_active_stat(self) -> None:
        """锁内调用：active 端点位置同步进 stats（M56 ledger 可观测）。"""
        self.stats["active_endpoint"] = (f"{self._active + 1}/"
                                         f"{len(self.endpoints)}")

    def _note_failure(self, url: str) -> None:
        with self._lock:
            idx = self.endpoints.index(url)
            nxt = (idx + 1) % len(self.endpoints)
            if nxt != idx:
                self.stats["failovers"] += 1
            self._active = nxt
            self._succ_on_backup = 0
            self._sync_active_stat()

    def _note_success(self, url: str) -> None:
        with self._lock:
            self._active = self.endpoints.index(url)
            if self._active == 0:
                self._succ_on_backup = 0
                self._sync_active_stat()
                return
            self._succ_on_backup += 1
            if self._succ_on_backup >= self.fallback_after:
                self._active = 0      # 试探回主；还挂的话下次会再切走
                self.stats["fallbacks"] += 1
                self._succ_on_backup = 0
            self._sync_active_stat()

    def _note_probe_success(self, url: str) -> None:
        """探活成功：视同 url 一次成功证据（不动 active——url 本来就
        不是 active，真实切换留给下一次调用自然发生）。"""
        with self._lock:
            self.stats["probe_ok"] += 1
            if self.endpoints.index(url) == self._active:
                return
            self._succ_on_backup += 1
            if self._succ_on_backup >= self.fallback_after:
                self._active = 0      # 与流量回切同款试探
                self.stats["fallbacks"] += 1
                self._succ_on_backup = 0
                self._sync_active_stat()

    # -------------------------------------------------------- health probe
    def _health_loop(self) -> None:
        while True:
            time.sleep(self.health_interval)
            with self._lock:
                # 只探主端点（index 0）——探活唯一目的是加速**回切**；
                # active 本来就是主时无目标（切走由真实失败驱动就够快）
                targets = [self.endpoints[0]] if self._active != 0 else []
            for u in targets:
                try:
                    req = urllib.request.Request(f"{u}/v1/models")
                    with urllib.request.urlopen(req, timeout=2.0) as r:
                        r.read()
                    self._note_probe_success(u)
                except OSError:      # URLError/HTTPError/超时——都是不健康
                    with self._lock:
                        self.stats["probe_fail"] += 1

    # --------------------------------------------------------------- chat
    async def _chat_once(self, url: str, body: bytes) -> str:
        """打单个端点的一次非流式补全（思考模型自动关思考）。"""
        req = urllib.request.Request(
            f"{url}/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            raw = await asyncio.to_thread(
                urllib.request.urlopen, req, timeout=self.timeout)
            data = json.loads(raw.read())
            self.stats["calls"] += 1
            usage = data.get("usage") or {}
            self.stats["prompt_tokens"] += usage.get("prompt_tokens", 0)
            self.stats["completion_tokens"] += usage.get("completion_tokens", 0)
            content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
            if not isinstance(content, str):
                raise ModelError("no content in response")
            self._note_success(url)
            return content
        except Exception as e:  # noqa: BLE001 —— 切换/降级统一口径
            self.stats["errors"] += 1
            raise ModelError(str(e)) from e
        finally:
            self.stats["ttfts"].append(time.perf_counter() - t0)

    async def chat(self, messages: list[dict], max_tokens: int = 256,
                   temperature: float = 0.3) -> str:
        """一次补全，返回完整文本。active 端点失败依次切换，全挂才抛。"""
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }).encode()
        last: ModelError | None = None
        for url in self._endpoint_order():
            try:
                return await self._chat_once(url, body)
            except ModelError as e:
                last = e
                self._note_failure(url)
        raise last if last else ModelError("no endpoint attempted")

    # -------------------------------------------------------- chat_stream
    def _stream_sync(self, body: bytes, url: str):
        """同步 SSE 生成器（在线程里跑）：yield 每个 delta 文本块。

        keepalive 行跳过；[DONE] 结束；坏 chunk 丢弃不断流。usage
        记账在流里的最后一个 chunk（带 usage 的那个）补。
        """
        req = urllib.request.Request(
            f"{url}/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    return
                try:
                    data = json.loads(payload)
                except (json.JSONDecodeError, ValueError):
                    continue
                usage = data.get("usage") or {}
                if usage:
                    self.stats["prompt_tokens"] += usage.get(
                        "prompt_tokens", 0)
                    self.stats["completion_tokens"] += usage.get(
                        "completion_tokens", 0)
                delta = ((data.get("choices") or [{}])[0]
                         .get("delta", {}).get("content"))
                if delta:
                    yield delta

    async def chat_stream(self, messages: list[dict], max_tokens: int = 256,
                          temperature: float = 0.3):
        """流式补全：async 生成器，逐块 yield 模型输出文本。

        stats：calls 在流**结束**时 +1（挂掉的流记 error 不记 call），
        ttft 锚首个 delta。
        M51 failover：只在**尚未 yield 任何 chunk** 时允许切端点——
        连接在首字节前挂掉（拒绝/超时/5xx），换下一端点重开整条流；
        一旦 yield 过 chunk 就不再切（重开会重复已 emit 的内容，
        半截流失败照旧抛给模板走 ERR 降级，语义与单端点时一致）。
        """
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            # 流式下 usage 默认不发；账本记账（ledger 模板 /
            # ledger_drift 探针）靠这个——mlx_lm 支持，不支持的实现
            # 静默忽略，记账退化为只数 calls（completion_tokens 不涨）
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }).encode()
        first_chunk = True
        last: ModelError | None = None
        for url in self._endpoint_order():
            t0 = time.perf_counter()
            try:
                gen = self._stream_sync(body, url)
                while True:
                    chunk = await asyncio.to_thread(next, gen, None)
                    if chunk is None:
                        break
                    if first_chunk:
                        self.stats["ttfts"].append(
                            time.perf_counter() - t0)
                        first_chunk = False
                    yield chunk
                self.stats["calls"] += 1
                self._note_success(url)
                return
            except Exception as e:  # noqa: BLE001 —— 与 chat 同款降级
                self.stats["errors"] += 1
                last = ModelError(str(e))
                self._note_failure(url)
                if not first_chunk:
                    # 已 yield 过内容：切端点会重复 emit，直接失败
                    raise ModelError(str(e)) from e
        raise last if last else ModelError("no endpoint attempted")
