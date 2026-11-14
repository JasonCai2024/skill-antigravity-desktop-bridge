# AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

专为**跨智能体协作（Multi-Agent Collaboration）与自动化流水线**设计的桌面端通信桥梁。
外部智能体（Claude Code、Cursor、OpenClaw、MiniMax Code、Hermes、Python 脚本等）可以通过本技能直接与运行中的 **Google AntiGravity 桌面版 (Desktop / Electron)** 进行高可靠交互。

---

## 核心特性

- 🔌 **官方原生 RPC 通道**：基于桌面版后台守护进程 `language_server.exe` 提供的官方 `agentapi` 接口，无视前台窗口遮挡、无视焦点争抢、零界面侵入；
- 🛡️ **前置多维目标核验（Target Verification）**：在发送前主动调用 `get-conversation-metadata` 和注解校验会话 ID、标题及工作区路径，提供 `--expect-title` 与 `--expect-workspace` 强防呆机制，遇错误或不匹配立即阻断；
- 🏷️ **语意委托封装与身份真实性（Delegation Framing）**：
  - 明确底层事实：`agentapi send-message` 接口由语言服务硬编码记录为 `SYSTEM_MESSAGE` / `source: "SYSTEM"`，无法伪造为普通用户 `USER_EXPLICIT` 输入框输入；
  - 默认对转达内容附加 `【代用户转达】` 语义封装与普通工作指令边界约束，标题默认为 `转达用户工作指示`，防止接收端误将其当成高权限系统特权指令；
- 📦 **并发安全的内容绑定送达校验**：监控 `messages/` 目录的新增文件并精确核对消息内容，彻底避免并发场景下的消息 ID 误认；细分 `queued_undelivered` -> `delivered_to_session` -> `consumed_and_read` -> `in_transcript` 四阶段流转；
- 🎯 **鲁棒的最终回复提取与防重发**：自动跳过包含 `tool_calls` 的中间步骤，结合静默稳定期（Settle check）提取真正的收敛答复；等待超时如实告警，**严格不执行自动重发**；
- 🔒 **敏感凭据脱敏防护**：自动对后台 CSRF 鉴权令牌进行脱敏显示，杜绝日志泄露。

---

## 双端架构选型对比

| 维度 | 桌面版桥接 (`skill-antigravity-desktop-bridge`) | 命令行版桥接 (`skill-antigravity-cli-bridge`) |
| :--- | :--- | :--- |
| **目标环境** | AntiGravity 桌面版 (Electron) | AntiGravity 命令行版 (`agy.exe` 在终端中) |
| **通信机制** | 后台常驻 `language_server.exe` gRPC/HTTP | Win32 终端模拟器窗口激活 + 剪贴板粘贴 |
| **消息底层身份** | 协议级系统消息（`type: SYSTEM_MESSAGE`） | 模拟人类键盘输入（`type: USER_INPUT`） |
| **工作指令属性** | 采用“代用户转达”语意封装约束为普通工作指令 | 天然呈现为普通用户输入 |
| **并发归属校验** | 按消息内容精确核验落盘文件与 transcript step | 监听 `transcript.jsonl` 中 `USER_INPUT` 轮次递增 |
| **新会话能力** | 原生 `new-conversation`（初始步骤为 `USER_EXPLICIT`） | 启动新终端进程或 `agy -p` 无头模式 |

---

## 快速上手

### 1. 探查桌面端服务状态
```bash
python scripts/desktop_bridge.py discover
```

### 2. 查看会话元数据与前置核验
```bash
python scripts/desktop_bridge.py metadata "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" --expect-title="test" --expect-workspace="ForAgent"
```

### 3. 代表用户向桌面版会话发送工作指示
```bash
# 异步发送（默认带【代用户转达】语义封装与送达校验）
python scripts/desktop_bridge.py send -s "<conversation_id>" -p "请复核最新修改" --expect-workspace="ForAgent"

# 同步等待最终答复（排除中间工具调用，超时不重发）
python scripts/desktop_bridge.py send -s "<conversation_id>" -p "生成单元测试" --wait --timeout=60
```

### 4. 在桌面版一键开辟新会话
```bash
python scripts/desktop_bridge.py new -p "分析当前代码库性能瓶颈" --model=flash --title="性能分析专项"
```

### 5. 读取会话最新收敛答复
```bash
python scripts/desktop_bridge.py read-reply -s "<conversation_id>"
```
