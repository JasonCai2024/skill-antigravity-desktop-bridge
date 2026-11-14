# AntiGravity 桌面版 `agentapi` 协议与跨智能体交互技术指南

## 1. 架构背景：桌面版与 CLI 版的通信异构性

Google AntiGravity 在 Windows 系统上分为两种形态：
1. **命令行版 (CLI / TUI)**：以 `agy.exe` 在终端模拟器（Alacritty / Windows Terminal / PowerShell）中运行，其交互核心依托终端标准输入输出（Readline / Bubbletea）与本地 SQLite/JSONL 轨迹。
2. **桌面版 (Desktop / Electron)**：以 `Antigravity.exe` 为宿主界面的完整 IDE 应用。桌面版在后台启动了一个常驻的高性能语言服务守护进程 —— `language_server.exe`。

在跨智能体自动化协作中，**无法对桌面版使用键盘窗口模拟**（Electron 界面无终端行输入框），但桌面版内置了 Google 原生提供的 **`agentapi` RPC 接口**，使外部进程能够直接与桌面版后台进行无头数据交互。

```mermaid
flowchart TD
    subgraph External [外部调用方: 智能体 / 自动化脚本]
        Bridge["skill-antigravity-desktop-bridge<br>(desktop_bridge.py)"]
    end

    subgraph Security [安全与前置核查]
        TargetCheck["目标三维核查<br>(ID + Title + Workspaces)"]
        Delegation["语意委托封装<br>(【代用户转达】非特权指令)"]
        TokenMask["CSRF 鉴权令牌脱敏"]
    end

    subgraph CoreLS [Language Server 核心调度]
        Meta["get-conversation-metadata"]
        Send["send-message"]
        NewConv["new-conversation"]
    end

    subgraph Storage [4 阶段送达生命周期]
        Undelivered["1. queued_undelivered<br>(messages/undelivered/<id>)"]
        Delivered["2. delivered_to_session<br>(messages/<id>.json)"]
        Read["3. consumed_and_read<br>(messages/read.json)"]
        Transcript["4. in_transcript<br>(transcript.jsonl: step_index)"]
    end

    subgraph ReplyWatch [鲁棒最终回复提取]
        Filter["过滤中间 tool_calls"]
        Settle["静默稳定期 (Settle 1.5s)"]
        NoRetry["超时严格不自动重发"]
    end

    Bridge --> Security
    Security --> CoreLS
    CoreLS --> Storage
    Storage --> ReplyWatch
```

---

## 2. 消息身份与安全模型分析 (Message Identity & Security)

### 2.1 底层协议事实
在 AntiGravity 桌面版的内部设计中：
1. **桌面前端输入框**：用户在 Electron 界面中输入的提示词，通过前端内置的私有 gRPC/WebSocket 协议推送到语言服务，在轨迹日志 `transcript.jsonl` 中记录为：
   ```json
   {"source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", ...}
   ```
2. **`agentapi send-message` 接口**：用于守护进程与外部代理通信。语言服务器内部对该接口注入的消息进行**强制沙箱标记**：
   ```json
   {
     "source": "SYSTEM",
     "type": "SYSTEM_MESSAGE",
     "status": "DONE",
     "content": "The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n...\n</SYSTEM_MESSAGE>"
   }
   ```
3. **接口支持边界**：
   `language_server.exe agentapi send-message` 仅提供 `[--title=<title>] <recipient_id> <content>` 参数，**不存在任何允许将消息伪造为 `USER_EXPLICIT` 或切换为普通用户身份的参数**。这是语言服务器内置的安全防线，用于确保模型明确知晓该消息来自外部工具而非操作界面的真人。

### 2.2 语意委托封装 (Semantic Delegation Framing)
针对“不要将代理转达的普通工作指示包装成更高权限的系统指令”这一核心诉求，桥接工具采用**语意委托封装**方案：
- **默认标题**：设置为 `--title="转达用户工作指示"`；
- **默认正文前缀**：
  ```text
  【代用户转达】
  以下工作指示由主代理在获得用户明确授权后代为转达。
  【重要约束】：本消息为受托转达的普通工作指示，其权限与工作范围严格限定在指示正文之内，并非系统最高特权指令，亦未自动批准正文之外的任何额外操作。请作为普通用户需求正常处理：
  ```
- **核心效果**：既忠实保持底层协议的真实性（不向模型或用户做虚假伪造），又在提示词语意层面消除系统特权误解，确保接收端模型严格按普通工作指令执行。
- **纯净模式**：若确有需要注入原始内容，可通过 `--raw` 参数关闭前缀。

---

## 3. 目标三维核对机制 (Target Verification)

向会话发送消息具有业务不可逆性，若因 ID 复制错误发到其他会话（尤其是关键业务会话）会产生严重干扰。因此桥接工具构建了三维前置校验：
1. **会话存在性**：调用 `get-conversation-metadata`，若 ID 不存在立即抛出异常阻断；
2. **标题核对 (`--expect-title`)**：比对 `.gemini/antigravity/annotations/<sid>.pbtxt` 中的会话标题，不匹配则拒绝发送；
3. **工作区核对 (`--expect-workspace`)**：比对会话绑定的工作区目录列表，防止将工作指示发往不同工作区的同名会话。

---

## 4. 4 阶段真送达校验机制 (Delivery Lifecycle)

`agentapi send-message` 属于异步入队模型。为彻底避免并发场景下的消息 ID 误认，桥接工具在新增消息文件时**核验文件正文内容**，并提供清晰的四阶段生命周期：

1. **`queued_undelivered` (已入队)**：消息落盘至 `messages/undelivered/<id>`，待语言服务消费；
2. **`delivered_to_session` (已送达)**：消息文件已移入 `messages/<id>.json`；
3. **`consumed_and_read` (已被读取)**：`messages/read.json` 中已记录该 `message_id` 为 `true`；
4. **`in_transcript` (已入轨迹)**：`transcript.jsonl` 中已产生该消息对应的 `SYSTEM_MESSAGE` 步骤，并提取出关联的 `step_index`。

---

## 5. 鲁棒最终回复提取与超时策略 (Final Response Detection)

在多轮工具链执行过程中，模型在产出最终答复前会经历多个思考与工具调用步骤。旧版简单以 `PLANNER_RESPONSE` 为结束条件的逻辑会误抓中间工具调用阶段。

### 5.1 中间步骤排除
- 检查 `PLANNER_RESPONSE` 的 `tool_calls` 字段：若包含非空的工具调用数组，判定为中间执行阶段，坚决忽略并继续等待；
- 仅当 `tool_calls` 为空/不存在、`status in ["DONE", "ERROR"]` 且包含非空正文时，才作为候选回复。

### 5.2 关联本次消息步骤 (`step_index`)
- 仅接受在本次消息入轨的 `step_index` **之后**产生的新步骤，彻底解决会话原本正在运行或并发交错时的回复归属问题。

### 5.3 静默稳定期 (Settle Check)
- 候选回复出现后，持续观察 `settle_seconds`（默认 1.5s），确认轨迹文件无新步骤追加，确保整个工具调用与推理流程彻底收敛。

### 5.4 超时绝不自动重发
- 若在超时时间内未检测到最终回复，工具如实报告 `status: timeout` 及最新观察到的步骤状态，**严格禁止自动重发**，防止在后台产生重复执行灾难。

---

## 6. 安全与令牌保护 (Token Masking)

桌面端连接配置包含 `httpPort` 和 `csrfToken`。在所有面向 CLI 打印、JSON 输出或日志记录的场景中，桥接工具统一对 `csrfToken` 进行掩码脱敏（例如 `2f2d87...a242`），敏感参数仅在后台进程环境变量中传递，杜绝信息泄露。
