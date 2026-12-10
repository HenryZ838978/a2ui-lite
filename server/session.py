"""Session：权威树 + 帧生产。diff 在服务端做（铁律 5），客户端只 apply。"""
from __future__ import annotations

import itertools
from typing import Any

from proto.a2ui import apply_patch, sanitize_patch

_seq = itertools.count(1)
_sid = itertools.count(1)


def new_session_id() -> str:
    return f"s{next(_sid):04d}"


class Session:
    """一个 harness session = 一锅 = 一个 tab。"""

    def __init__(self, session_id: str, template_id: str, params: dict | None = None):
        self.id = session_id
        self.template_id = template_id
        self.params = params or {}
        self.tree: dict | None = None
        self.seq = 0          # 帧序号：initial=0，之后每个 patch +1
        self.closed = False

    # ------------------------------------------------ frames

    def open_frame(self, tree: dict) -> dict:
        """唯一一次整树（frame.initial）。"""
        assert self.tree is None, "frame.initial already sent"
        self.tree = tree
        return {"type": "frame.initial", "session_id": self.id,
                "seq": 0, "root": tree}

    def patch_frame(self, ops: list[dict]) -> dict | None:
        """清洗 → 应用到权威树 → 产出 frame.patch。空 ops 返回 None（不发空帧）。"""
        clean = sanitize_patch(ops)
        if not clean:
            return None
        self.tree = apply_patch(self.tree, clean)
        self.seq += 1
        return {"type": "frame.patch", "session_id": self.id,
                "seq": self.seq, "ops": clean}

    # ------------------------------------------------ 状态

    def snapshot_frame(self) -> dict:
        """session.resume 用：当前权威树作为新的 frame.initial。

        M48 修复：不再把 seq 归零。归零在单 viewer 时代无害（resume 的
        就是断连重连的同一个客户端），但 fanout（M43）后一个 co-viewer
        resume 会把整条 session 的 seq 空间倒退——一直在线的其他 viewer
        会看到 seq 回卷重放，客户端 seq 防护把后续帧全当过期丢掉，触发
        冻结+全树重拉。快照 initial 带当前权威 seq，resume 客户端从该值
        续流（客户端 lastSeq = initial.seq），在线 viewer 不受影响。
        """
        assert self.tree is not None, "no tree to snapshot"
        return {"type": "frame.initial", "session_id": self.id,
                "seq": self.seq, "root": self.tree}

    def close(self) -> dict:
        self.closed = True
        return {"type": "session.close", "session_id": self.id}


def next_global_seq() -> int:
    """测试用：暴露内部计数器。"""
    return next(_seq)
