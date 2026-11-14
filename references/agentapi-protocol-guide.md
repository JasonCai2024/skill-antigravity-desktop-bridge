# AntiGravity 桌面版 `agentapi` 协议与守护进程交互技术指南

## 1. 架构背景：桌面版与 CLI 版的通信异构性

Google AntiGravity 在 Windows 系统上分为两种形态：
1. **命令行版 (CLI / TUI)**：以 `agy.exe` 在终端模拟器（Alacritty / Windows Terminal / PowerShell）中运行，其交互核心依托终端标准输入输出（Readline / Bubbletea）与本地 SQLite/JSONL 轨迹。
2. **桌面版 (Desktop / Electron)**：以 `Antigravity.exe` 为宿主界面的完整 IDE 应用。桌面版在后台启动了一个常驻的高性能语言服务守护进程 —— `language_server.exe`。

在跨智能体自动化协作中，**无法对桌面版使用键盘窗口模拟**（Electron 界面无终端行输入框），但桌面版内置了 Google 原生提供的 **`agentapi` RPC 接口**，使外部进程能够以第一公民身份与桌面版直接通信。

```mermaid
flowchart TD
    subgraph External [外部调用方: 智能体 / 批处理脚本]
        Bridge["skill-antigravity-desktop-bridge<br>(desktop_bridge.py)"]
    end

    subgraph Discovery [1. 服务发现与鉴权获取]
        Daemon["~/.gemini/antigravity/daemon/hub_*.json"]
        Filter{"PID 存活过滤"}
        Daemon --> Filter
        Filter -->|提取活跃配置| Token["httpPort + csrfToken + lsVersion"]
    end

    subgraph Execution [2. 原生 agentapi RPC 通道]
        Env["注入 3 个环境变量<br>ANTIGRAVITY_LS_ADDRESS<br>ANTIGRAVITY_CSRF_TOKEN<br>ANTIGRAVITY_LS_VERSION"]
        LS["language_server.exe agentapi"]
    end

    subgraph CoreLS [3. Language Server 核心调度]
        Meta["get-conversation-metadata<br>(前置存在性校验)"]
        Send["send-message<br>(系统级消息入队)"]
        NewConv["new-conversation<br>(拉起新任务会话)"]
    end

    subgraph Storage [4. 消息流转状态机与真送达校验]
        Undelivered["messages/undelivered/<msgid><br>(0 字节入队标记)"]
        Delivered["messages/<msgid>.json<br>(完整系统消息落地)"]
        Read["messages/read.json<br>(标记已读并唤醒推理)"]
    end

    Bridge --> Discovery
    Token --> Env
    Env --> LS
    LS --> Meta
    LS --> Send
    LS --> NewConv
    Send --> Undelivered
    Undelivered --> Delivered
    Delivered --> Read
```

---

## 2. Daemon Hub 自动发现与鉴权协议

### 2.1 配置文件结构
当 AntiGravity 桌面版启动时，`language_server.exe` 会在用户主目录下注册其连接参数：
- 存放路径：`~/.gemini/antigravity/daemon/hub_<httpPort>.json`
- 文件结构样例：
```json
{
  "pid": 102976,
  "httpsPort": 62960,
  "httpPort": 62961,
  "lsVersion": "2.32.1",
  "csrfToken": "2f2d875e-7f0d-494b-a471-51a7e8eba242"
}
```

### 2.2 核心踩坑要点与规避机制
1. **历史残留死进程文件过滤**：
   在长期使用中，`daemon/` 目录下常积存十数个历史退出的 `hub_*.json` 文件。**必须通过 `psutil.pid_exists(pid)` 或 Win32 `OpenProcess` 逐个校验 PID 存活性**，仅连接真实存活的 LS 进程，否则会连到死端口导致超时。
2. **必须使用 `httpPort`，严禁使用 `httpsPort`**：
   - `httpPort` 承载明文 gRPC / HTTP 协议，供 `agentapi` 客户端通讯；
   - `httpsPort` 需经过 TLS 握手，直接发起 gRPC 会报错 `error reading server preface`。
3. **CSRF Token 动态轮转**：
   每次桌面版冷启动，`csrfToken` 都会重新生成，绝对不可在脚本中硬编码。

---

## 3. 官方 `agentapi` 命令行体系

外部调用时需配置环境变量：
```bash
ANTIGRAVITY_LS_ADDRESS="http://127.0.0.1:<httpPort>"
ANTIGRAVITY_CSRF_TOKEN="<csrfToken>"
ANTIGRAVITY_LS_VERSION="<lsVersion>"
```

### 3.1 `get-conversation-metadata <conversation_id>`
- **功能**：检索指定桌面会话的元数据（包含绑定工作区 URI、创建时间、项目 ID、模型等）；
- **核心价值**：**天然的前置存在性探针**。当传入不存在的会话 ID 时，LS 会直接返回 `rpc error: code = NotFound`。本技能利用该特性在发送消息前执行前置防御，杜绝产生孤立的无效落盘文件。

### 3.2 `send-message [--title=<title>] <recipient_id> <content>`
- **功能**：向指定的会话或自身投递消息。
- **消息人设**：发送的消息以 `sender: "system"`、`priority: "MESSAGE_PRIORITY_HIGH"` 注入。这种系统身份消息与人类在前端输入同权，能直接唤醒处于空闲或等待态的桌面智能体。

### 3.3 `new-conversation [--model=...] [--title=...] <prompt>`
- **功能**：在桌面版中动态开辟一段新任务会话并提交首轮指令。
- **参数支持**：
  - `--model`：支持模型档位（`flash_lite` / `flash` / `pro`）或具体模型 ID（如 `gemini-3.8-flash-high`）；
  - `--title`：自定义会话标题；
  - `--profile`：指定特定的系统 profile（如 `reviewer`）。

---

## 4. 真实送达校验机制 (Delivery Verification · 桌面版方案 C)

`send-message` 命令在服务端设计上属于异步入队模型：**哪怕收件人 ID 不存在，服务端也会返回成功回显**。因此单纯依赖 HTTP 退出码会导致严重的“假阳性投递”。

本技能构建了队列状态机级送达校验：

1. **Step 1: 前置元数据探针**
   发送前先调用 `get-conversation-metadata`，若目标不存在立即抛出 `NotFound` 异常中止，严禁无脑写入。
2. **Step 2: 目录快照比对**
   投递前记录目标会话 `~/.gemini/antigravity/brain/<id>/.system_generated/messages/` 目录下的文件集合。
3. **Step 3: 队列迁移追踪**
   - 消息成功入队时，会生成 `messages/undelivered/<msgid>`（0 字节标记）和 `messages/<msgid>.json`；
   - 目标会话被加载消费时，`undelivered/<msgid>` 被移出，同时在 `messages/read.json` 中写入 `{"<msgid>": true}`。
4. **Step 4: 明确状态交付**
   将流转结果精确区分为：
   - `consumed_and_read`：会话处于活跃状态，消息已进入上下文并被标记已读；
   - `delivered_to_session`：消息文件已落地；
   - `queued_undelivered`：消息已在队列中，等待桌面端激活该会话。
