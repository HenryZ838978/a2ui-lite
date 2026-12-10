# proto/ · A2UI 子集协议真相

- `a2ui.py`：唯一实现。组件词汇表（22 个）、props 白名单、id 规则、patch op 语义、树应用算法、事件格式。server/ 与 probes/ 必须 import 它，禁止复制常量。
- `test_a2ui.py`：单测（pytest）。跑法：`.venv/bin/python -m pytest proto/ -q`。

## 语义要点（与 context/A2UI.md 一致）

1. 节点 `{type, id, props, children?}`；id 全局唯一、patch 稳定（`^[a-z][a-z0-9_]{0,63}$`）。
2. 消息：`session.open` / `session.resume`（重连恢复：server 回放当前权威树为新 frame.initial、seq 归零续流，断连后 session 存活 TTL 600s）/ `session.pause`·`session.unpause`（tab 切后台：剧本协程在下一个 emit 点挂起——patch 停产、权威树停长、seq 冻结；unpause 后原 seq 连续续流，不回放不重排；消息级校验 valid_session_msg：非 dict 缺 session_id / 空串 → bad_session_msg）/ `frame.initial`（resume 场景每连接一次）/ `frame.patch` / `interaction` / `session.close`。
3. patch op 按 **id** 定位（非 JSON Pointer）：`add{parent,index,node}`、`remove{target}`、`replace{target,node}`（保 id）、`move{target,parent,index}`。
4. 值纪律：模型只产「意图」（type + slot 名 + 事件名）；敏感/数据值由 host server 填充。
5. 修复策略：未知 type 丢弃、非法 prop 剔除、坏 id 重生成、replace id 不一致强制对齐——**永远不抛异常断流**。
