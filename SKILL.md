---
name: skill-antigravity-desktop-bridge
description: 向运行在 Windows 上的 AntiGravity 桌面版 (Desktop / Electron) 会话发送消息、拉起新会话并捕获最终响应。基于桌面版后台守护进程 Language Server 的官方 agentapi RPC 通道，具备前置目标核查、语意委托封装、消息队列真送达流转校验与抗中间工具调用的最终答复提取能力。适用于外部智能体对 AntiGravity 桌面版的无头任务调度与多智能体协同。
disable-model-invocation: false
user-invocable: true
argument-hint: [action, session_id, prompt]
---

# Skill AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

## 概述 (Overview)

本技能专为**外部智能体向 AntiGravity 桌面版（Desktop / Electron）派发任务与协同交互**设计。

与针对命令行终端模拟器的 `skill-antigravity-cli-bridge`（TUI 窗口焦点按键模拟）不同，本技能基于桌面版后台 Language Server 守护进程内置的**官方原生 `agentapi` RPC 接口**：
1. **纯后台无头通信**：无需获取窗口焦点、不依赖终端模拟器输入框、不触发屏幕按键模拟，以 RPC 通道将提示词安全注入目标会话；
2. **消息身份与语意委托封装 (Delegation Framing)**：
   - **底层协议事实**：AntiGravity 语言服务器的 `agentapi send-message` 接口在协议与轨迹中硬编码记录为 `source: "SYSTEM"`, `type: "SYSTEM_MESSAGE"`，并带有客户端官方声明 `The following is a <SYSTEM_MESSAGE> not actually sent by the user`。目前语言服务器未提供外部将注入消息标记为 `USER_EXPLICIT`（普通用户输入框）的参数；
   - **语意防提权封装**：为防止接收端智能体将代理转达的普通工作指示误判为更高权限的系统指令，桥接工具默认采用“语意委托封装”，前缀自动附加 `【代用户转达】` 并限定工作边界，标题默认为 `转达用户工作指示`；
3. **目标会话多维前置核查**：在投递前通过 `get-conversation-metadata` 和注解校验目标会话 ID、标题及工作区，支持 `--expect-title` 与 `--expect-workspace` 强防呆拦截，杜绝发错会话；
4. **并发安全的内容绑定送达校验**：监控 `messages/undelivered/` 队列、`messages/<msgid>.json` 落盘、`read.json` 消费以及 `transcript.jsonl` 入轨，比对新增消息文件的内容，彻底杜绝并发场景下的消息 ID 误认；
5. **鲁棒的最终回复提取**：自动排除中间思考与工具调用步骤（`tool_calls`），结合静默稳定期（Settle check）提取真正的收敛答复；超时策略严格告警，**绝不自动重发**，防止重复执行业务逻辑；
6. **安全脱敏防护**：自动对后台 CSRF 鉴权令牌进行脱敏保护，杜绝敏感凭据泄露。

---

## 核心脚本与文档位置

- 桥接主脚本：[desktop_bridge.py](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/scripts/desktop_bridge.py)
- 协议与架构深度指南：[agentapi-protocol-guide.md](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/references/agentapi-protocol-guide.md)

---

## 核心使用方法 (Usage)

### 1. 探查桌面端守护进程与活跃会话 (`discover`)

在调度前，快速检查当前桌面版是否启动、LS 端口及最近的活跃会话（自动脱敏 CSRF 令牌）：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" discover
```

### 2. 前置核查指定桌面会话元数据 (`metadata`)

核对目标会话所绑定的工作区目录、创建时间、标题与项目 ID；可传入 `--expect-title` 或 `--expect-workspace` 进行预检：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" metadata "<conversation_id>" --expect-title="出题" --expect-workspace="ForAgent"
```

### 3. 向桌面版会话发送工作指示 (`send`)

#### (1) 代表用户发送工作指示 (默认开启委托封装与送达校验)
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "请分析当前模块的代码覆盖率" \
  --expect-workspace="ForAgent"
```

#### (2) 发送并等待桌面端最终回复 (`--wait`)
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "请重构当前目录下的工具脚本" \
  --expect-title="模块开发" \
  --wait --timeout 60
```
> [!NOTE]
> `--wait` 逻辑会自动追踪本次消息入轨的 `step_index`，跳过包含 `tool_calls` 的中间步骤，并在模型完成输出且文件保持静默稳定（默认 1.5s）后提取最终答复。若超时，工具会如实输出已等待时间与最新观察到的步骤状态，**严格不进行自动重发**。

#### (3) 原始模式发送 (`--raw`)
若无需附加 `【代用户转达】` 语义封装前缀，可指定 `--raw` 传入纯净 Prompt：
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "纯净提示词内容" \
  --raw
```

### 4. 在桌面版拉起新会话并指派任务 (`new`)

直接在桌面版创建独立的新任务会话（此方式初始步骤会被系统记录为 `USER_EXPLICIT` / `USER_INPUT`）：

```powershell
# 指定模型档位与标题
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" new \
  -p "帮我审查最新策略代码" \
  --model=flash \
  --title="代码审查任务"
```

### 5. 回读桌面会话最新收敛答复 (`read-reply`)

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" read-reply -s "<conversation_id>"
```

---

## 送达生命周期状态说明

| 状态值 | 含义 | 说明 |
| :--- | :--- | :--- |
| `queued_undelivered` | 已入队待消费 | 消息文件落盘在 `messages/undelivered/<msgid>`，目标会话尚未载入或处理 |
| `delivered_to_session` | 已送达会话目录 | 消息文件已移入 `messages/<msgid>.json` |
| `consumed_and_read` | 已被会话读取消费 | `messages/read.json` 中已记录该 `message_id` 为 `true` |
| `in_transcript` | 已正式纳入会话轨迹 | 会话 `transcript.jsonl` 中已产生关联的 `SYSTEM_MESSAGE` 步骤 |
| `replied` | 已产出最终收敛答复 | 在本次消息步数之后已产生无未决工具调用的 `PLANNER_RESPONSE` |
| `timeout` | 等待超时 | 规定的超时内未观察到最终回复，**未执行自动重发** |

---

## 退出状态码契约

| 状态码 | 含义 | 排查建议 |
| :---: | :--- | :--- |
| **0** | 成功 | 消息成功入队、通过校验或成功获取数据 |
| **1** | 目标校验失败 / 参数错误 | 会话不存在、标题/工作区不匹配（防呆拦截）、桌面端未启动 |
| **2** | 送达校验失败 / 超时 | 消息未在规定时间内被会话队列落盘记录 |
