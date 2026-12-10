# APP_CONCEPT · 「清灶」—— 本机任务料理台

> 选型人：voxlab 无人值守执行者（2026-12-02 UTC）。Henry 只验收。

## 一句话

一个**本机后台任务料理 app**：像料理台上同时炖着几锅菜（长任务：模型推理、文件批处理、脚本跑批），每锅是一个 tab，实时看到火候（流式进度、日志尾巴、中间产物预览），关键动作（删文件、跑命令、花大显存的推理）弹出原生审批卡，确认后才动手。

App 名字：**清灶（Kitchen Pass）**——管好灶台上每一锅。

## 为什么是这个（对照 GOAL 选型标准）

| 标准 | 清灶怎么满足 |
|---|---|
| 高频、可反复使用 | 本机每天都要跑长任务（转换、批处理、模型调用），打开就看火候，天然日常。 |
| 单 app 内闭环 | 任务全部由 host server 在本机执行（生成文本、做计算、写文件到沙箱目录），不依赖跨 app 权限、不发网。 |
| 完成信号明确 | 每锅任务有明确的 done / failed + 产物清单，不是开放闲聊。验收场景可以 scripted 复现。 |
| 高风险动作有原生审批位 | 删除产物（L2 每次确认）、启动大模型推理占显存（L2）、首次访问某目录（L1 记住）、只读查看（L0 自动过）、清理全部历史（L3 确认+自动撤销上下文）。 |
| tab ↔ session 映射自然 | 一个 tab = 一锅 = 一个 harness session；新建 tab = session.open；切 tab = 前台/后台 session；关 tab = session.close；杀 App 重开 = session 恢复。 |

## 页面结构（3 个底部 tab + tab 内页面栈）

```
┌────────────────────────┐
│  灶台 (Kitchens)        │  tab 1：任务列表 + 新建任务
│  逛市集 (Market)?  ✗    │  ——不做，避免伪需求
│  我的 (Pantry)          │  tab 2：设置、审批策略、历史
└────────────────────────┘
```

- **tab 1「灶台」**：
  - 页面栈：任务列表（每锅一张卡：标题、progress、status、最新一行日志摘要）→ 点进**单锅详情**（骨架先行 → 流式明细：heading / list / text / badge / divider；底部动作 button 组）。
  - 「+ 新建」弹 sheet：从固定任务模板选（例：文本摘要、批量改名预演、目录清单生成、模型问答压测）。
- **tab 2「我的」**：审批级别策略（L0-L3 说明 + 偏好 toggle）、token 账本只读统计、连接状态（server 在线、模型端点延迟）。

任务模板是固定剧本（host server 内置），模型负责把每一步结果折叠成 A2UI 组件流——这样 token 账本有稳定对照（chat 路径 vs A2UI 路径跑同一模板）。

## 配色与形态

- 逻辑尺寸 390×844，等比缩放，禁止自由 resize。
- 双主题（M57 起）：深色厨房（灶黑底 #14120F、奶白正文 #F2EBDD）与
  浅色厨房（暖纸底 #F5F0E8、深墨正文 #2A251D）——NSColor dynamicProvider
  动态色实现，切换即时生效；暖橙强调（#E8842C，火）与成功绿/失败红是品牌
  色，两套主题同色。status 用 badge（成功绿 / 进行中橙 / 失败红）。
- 字体系统默认；无 WebView、无 HTML。

## 与架构的对应

```
mlx_lm.server (localhost:8800, Qwen3-4B-4bit 或 1.7B，待 STATE.md 定)
   ↓ OpenAI-compatible /v1/chat/completions
host server (server/, localhost:8900) —— session 管理、模板剧本、模型输出→A2UI 意图→patch
   ↓ WebSocket ws://localhost:8900/a2ui
清灶 App (app/, SwiftUI) —— tab=锅=session，原生渲染组件流
```

## 为什么不选别的（简记）

- 无人值守 todo/日记：完成信号弱、模型参与度低，A2UI 优势显不出来。
- 聊天助手：直接违反「不是聊天窗口」。
- 天气/新闻类：需要出网，违反自部署铁律。
- 文件管理器：审批位自然，但模型几乎无用武之地，退化成普通 GUI。
