# AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

专为**跨智能体协作（Multi-Agent Collaboration）与自动化流水线**设计的桌面端通信桥梁。
外部智能体（Claude Code、Cursor、OpenClaw、MiniMax Code、Hermes、Python 脚本等）可以通过本技能直接向运行中的 **Google AntiGravity 桌面版 (Desktop / Electron)** 已有会话以**真实普通用户身份**发送工作指令并获取收敛答复。

---

## 核心特性

- 👤 **原生普通用户消息身份（Native USER_EXPLICIT / USER_INPUT）**：
  基于桌面版语言服务的 Connect-RPC 官方接口（`SendUserCascadeMessage`），直接向已有桌面会话注入消息。在接收端轨迹中天然呈现为 `source: "USER_EXPLICIT"`, `type: "USER_INPUT"`，带有标准 `<USER_REQUEST>` 标签，无任何系统免责声明，与人类用户在桌面聊天框键入回车完全等价。
- 🏷️ **唯一客户端追踪标识（UUID Tracking Tag）**：
  自动为每条消息注入唯一的 `<!-- agy-msg-id: <uuid> -->` 注释标签，彻底消除同正文并发或重复发送场景下的消息归属混淆。
- 🛡️ **严格发送后轨迹隔离（Strict Baseline Trajectory Isolation）**：
  发送前锁定会话基线步长 `baseline_step`，入轨检索严格限定 `step_index > baseline_step`，杜绝误配历史旧步骤；未入轨坚决不猜测回复。
- ⏳ **守护进程级原生就绪等待（Native Idle Synchronization & Reply Extraction）**：
  集成官方 `WaitForConversationFullyIdle` RPC 阻塞等待模型及工具链收敛；严格排除中间工具调用（`tool_calls`）并配合静默稳定期核验；超时如实告警，**严格禁止自动重发**。
- 🔍 **目标三维前置核验（Target Pre-check）**：
  发送前自动校验会话 ID、标题与工作区路径，提供 `--expect-title` 与 `--expect-workspace` 强防呆拦截。
- 🔒 **敏感凭据脱敏防护**：
  自动对后台 CSRF 鉴权令牌进行脱敏保护。

---

## 发送模式对比

| 维度 | 普通用户模式 (默认推荐) | 系统消息模式 (`--as-system`) |
| :--- | :--- | :--- |
| **底层通道** | Connect-RPC (`SendUserCascadeMessage`) | CLI `agentapi send-message` |
| **消息身份** | `source: "USER_EXPLICIT"`, `type: "USER_INPUT"` | `source: "SYSTEM"`, `type: "SYSTEM_MESSAGE"` |
| **免责声明** | **无**（与人类输入完全同等） | 有（`not actually sent by the user...`） |
| **使用场景** | 代理转达工作指示、日常业务交互 | 自动化守护进程通知、系统健康告警 |

---

## 快速上手

### 1. 探查桌面端服务状态
```bash
python scripts/desktop_bridge.py discover
```

### 2. 前置核验会话元数据
```bash
python scripts/desktop_bridge.py metadata "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" --expect-workspace="ForAgent"
```

### 3. 以普通用户身份发送消息并等待回复
```bash
# 默认普通用户身份发送并等待最终答复
python scripts/desktop_bridge.py send -s "<conversation_id>" -p "请复核最新修改" --wait --timeout=60

# 纯净模式发送 (不附加追踪标签)
python scripts/desktop_bridge.py send -s "<conversation_id>" -p "纯净提示词" --no-tracking-id
```

### 4. 在桌面版一键开辟新会话
```bash
python scripts/desktop_bridge.py new -p "分析当前代码库架构" --model=flash --title="架构分析"
```

### 5. 读取会话最新收敛答复
```bash
python scripts/desktop_bridge.py read-reply -s "<conversation_id>"
```
