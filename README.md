# AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

专为**跨智能体协作（Multi-Agent Collaboration）与自动化流水线**设计的桌面端通信桥梁。
外部智能体（Claude Code、Cursor、OpenClaw、MiniMax Code、Hermes、Python 脚本等）可以通过本技能直接与运行中的 **Google AntiGravity 桌面版 (Desktop / Electron)** 进行高可靠交互。

---

## 核心特性

- 🔌 **官方原生 RPC 通道**：基于桌面版后台守护进程 `language_server.exe` 提供的官方 `agentapi` 接口，无视前台窗口遮挡、无视焦点争抢、零界面侵入；
- 🛡️ **前置存在性防呆（Pre-validation）**：在发送前主动调用 `get-conversation-metadata` 进行校验，遇不存在的会话 ID 立即中止并抛出针对性异常，从根源上杜绝垃圾落盘；
- 📦 **队列流转级真送达校验**：监控 `messages/undelivered/` 队列与 `messages/<msgid>.json` 落盘，精准区分“已入队等待消费”与“已由会话接收并标记已读”；
- ⚡ **原生多模型新建会话**：通过 `new-conversation` 在桌面端一键创建新会话，原生支持指定模型（`flash_lite` / `flash` / `pro` 等）与自定义标题；
- 🔄 **会话定位器协同**：与工作区已有技能 `skill-antigravity-session-locator` 深度联动，先通过定位器按标题/工作区找到桌面端会话 ID，再通过本技能进行无缝消息派发与回复提取。

---

## 双端架构选型对比

| 维度 | 桌面版桥接 (`skill-antigravity-desktop-bridge`) | 命令行版桥接 (`skill-antigravity-cli-bridge`) |
| :--- | :--- | :--- |
| **目标环境** | AntiGravity 桌面版 (Electron) | AntiGravity 命令行版 (`agy.exe` 在终端中) |
| **通信机制** | 后台常驻 `language_server.exe` gRPC/HTTP | Win32 终端模拟器窗口激活 + 剪贴板粘贴 |
| **发送身份** | 系统级高优先级（`sender: "system"`） | 模拟人类用户键盘输入（`USER_INPUT`） |
| **输入框清屏** | 无需清屏（直接落盘队列） | 必需（Bubbletea `Ctrl+A/K/U/Esc` 协议级清空） |
| **送达校验** | 监听 `messages/` 目录与 `read.json` 消费流转 | 监听 `transcript.jsonl` 中 `USER_INPUT` 轮次递增 |
| **新会话能力** | 原生 `new-conversation`（支持指定模型/标题） | 启动新终端进程或 `agy -p` 无头模式 |

---

## 快速上手

### 1. 探查桌面端服务状态
```bash
python scripts/desktop_bridge.py discover
```

### 2. 查看会话元数据
```bash
python scripts/desktop_bridge.py metadata "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6"
```

### 3. 向桌面版会话发送提示词
```bash
# 异步发送（确认写入消息队列即返回）
python scripts/desktop_bridge.py send -s "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6" -p "请复核最新修改"

# 同步等待（等待桌面端智能体完成回复）
python scripts/desktop_bridge.py send -s "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6" -p "生成单元测试" --wait
```

### 4. 在桌面版一键开辟新会话
```bash
python scripts/desktop_bridge.py new -p "分析当前代码库性能瓶颈" --model=flash --title="性能分析专项"
```

### 5. 读取会话最新回复
```bash
python scripts/desktop_bridge.py read-reply -s "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6"
```

---

## 退出状态码说明

- **0**：执行成功并完成预期校验
- **1**：参数错误、会话不存在或桌面端守护进程未运行
- **2**：送达校验失败（未在规定时间内检测到消息文件落盘）
