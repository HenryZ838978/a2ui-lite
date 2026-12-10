# A2UI 子集规范（本任务唯一协议真相）

设计目标：token 便宜、原生材质化、增量流、双向交互。固定词汇表是 token 纪律的根——每加一个组件或字段都要过 `probes/probe_token_ledger.py`。

## 组件词汇表（≤ 22 个）
- 结构：`container` `column` `row` `list` `grid` `section`
- 内容：`text` `heading` `image` `badge` `divider`
- 交互：`button` `toggle` `text_field` `select` `slider`
- 状态：`progress` `status` `skeleton`
- 审批：`approval`（L0-L3）

组件节点：`{ "type", "id", "props", "children" }`。`id` 全局唯一且 patch 稳定。

## 流语义
- `session.open {session_id, task}` —— 客户端 → 服务端。
- `frame.initial {tree}` —— 唯一一次整树。
- `frame.patch {ops}` —— 之后全部增量；ops 支持 `add / remove / replace / move`（JSON-Patch 风格，按 `id` 定位）。
- `interaction {node_id, event, value}` —— 客户端 → 服务端（按钮、表单、审批确认）。
- `session.close {session_id}`。
- 传输：本地 WebSocket（默认 `ws://localhost:8900/a2ui`）或 SSE + POST。

## 审批组件
`approval` props：`{ level: L0|L1|L2|L3, title, detail, confirm_label, cancel_label, expiry }`。
- L0 只读，自动过。
- L1 首次授权，记住。
- L2 每次确认。
- L3 确认 + 自动撤销。
确认/取消走 `interaction`（`node_id` 指向该 approval 组件）。

## 服务端绑定与 token 纪律
- 模型只产出「组件意图」（type + slots + 事件名），**不接触敏感数据值**；数据值由 host server 从本地任务状态填充。
- 词汇表 + props 常量集合写死在 system prompt，重复会话复用前缀（KV 缓存）。
- 模型输出必须校验：坏 JSON / 未知组件 / 未知 id → 服务端修复或降级为静态组件，不许断流。
