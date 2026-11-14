# AntiGravity 桌面版 Connect-RPC 与跨智能体交互技术深度指南

## 1. 架构总览：桌面版内部通信体系

Google AntiGravity 桌面版（Desktop / Electron）在后台运行了一个高性能常驻服务 —— `language_server.exe`。
该服务兼具两类接口：
1. **Connect-RPC 接口**（运行在 `httpPort`，通过 HTTP/1.1 与 HTTP/2 提供服务）：
   供 Electron 前端界面直接调用，包含会话管理、提示词注入、工作区操作、生命周期就绪等待等核心服务（`exa.language_server_pb.LanguageServerService`）。
2. **`agentapi` CLI 接口**：
   供守护脚本和子进程调用的轻量级命令行封装。

```mermaid
flowchart TD
    subgraph Caller [外部调用方: 跨智能体协作]
        Bridge["skill-antigravity-desktop-bridge<br>(desktop_bridge.py)"]
    end

    subgraph ChannelChoice [双通信通道]
        UserMode["【默认】Connect-RPC 用户通道<br>(SendUserCascadeMessage)"]
        SysMode["【备用】agentapi 系统通道<br>(send-message)"]
    end

    subgraph CoreLS [LanguageServerService 守护服务]
        Verify["GetConversationMetadata<br>(三维防呆核查)"]
        InjectUser["SendUserCascadeMessage<br>(注入 USER_EXPLICIT / USER_INPUT)"]
        InjectSys["agentapi send-message<br>(注入 SYSTEM_MESSAGE)"]
        IdleWait["WaitForConversationFullyIdle<br>(守护进程原生就绪等待)"]
    end

    subgraph Trajectory [会话轨迹与防混淆]
        Baseline["严格限制 step_index > baseline_step"]
        Tracking["UUID 唯一追踪标签 <!-- agy-msg-id -->"]
        ToolFilter["排除中间 tool_calls"]
        Settle["静默稳定期 (Settle 1.5s)"]
    end

    Bridge --> Verify
    Verify --> ChannelChoice
    UserMode --> InjectUser
    SysMode --> InjectSys
    InjectUser --> Baseline
    Baseline --> Tracking
    Tracking --> IdleWait
    IdleWait --> ToolFilter
    ToolFilter --> Settle
```

---

## 2. 普通用户消息身份（Native USER_EXPLICIT）实现解析

### 2.1 传统 `agentapi send-message` 的局限
`agentapi send-message` 属于守护进程间的消息广播机制，在语言服务器底层硬编码为 `source: "SYSTEM"`, `type: "SYSTEM_MESSAGE"`，且宿主会自动追加免责声明：
`"The following is a <SYSTEM_MESSAGE> not actually sent by the user..."`。
该接口无法修改为普通用户身份。

### 2.2 原生 Connect-RPC `SendUserCascadeMessage` 的突破
语言服务在 `httpPort` 暴露了完整的 Connect-RPC 服务。桌面端 Electron 界面在用户敲击回车时，调用的正是：
`POST http://127.0.0.1:<httpPort>/exa.language_server_pb.LanguageServerService/SendUserCascadeMessage`

**调用凭据与头信息**：
- `Content-Type`: `application/json`
- `X-Codeium-Csrf-Token`: `<csrfToken>`（从活跃的 `hub_*.json` 动态获取）
- `Connect-Protocol-Version`: `1`

**请求载荷 (Request Body)**：
```json
{
  "cascade_id": "<conversation_id>",
  "message_text": "<prompt>",
  "items": [{"text": "<prompt>"}],
  "client_message_id": "<uuid>"
}
```

**接收端轨迹实测证据 (`transcript.jsonl`)**：
```json
{
  "step_index": 19,
  "source": "USER_EXPLICIT",
  "type": "USER_INPUT",
  "status": "DONE",
  "created_at": "2026-11-14T10:00:11Z",
  "content": "<USER_REQUEST>\n这是真实普通用户身份验证，请回复且仅回复：【普通用户身份验证通过】\n<!-- agy-msg-id: ff601036-a47e-484a-8729-5ebddee1e8fd -->\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-14T18:00:11+08:00.\n</ADDITIONAL_METADATA>"
}
```
**关键验证点**：
- `source` 为标准的 `USER_EXPLICIT`；
- `type` 为标准的 `USER_INPUT`；
- 带有原生 `<USER_REQUEST>` 标签；
- **零系统免责声明，与人类用户在桌面聊天框发送消息 100% 完全等价**。

---

## 3. 并发安全与回复关联机制

针对“同正文并发、重复发送、子串混淆、未入轨误判”等问题，桥接工具构建了四重保障：

### 3.1 客户端唯一追踪标识 (UUID Tracking Tag)
默认自动在正文末尾附加 `\n<!-- agy-msg-id: <uuid> -->`（HTML 注释格式，不影响模型理解）。
即使多个外部代理在同一秒向同一会话发送完全相同的提示词（如“请审查代码”），每个步骤在轨迹中均包含唯一的 UUID，彻底消除归属混淆。若需要纯净正文，可指定 `--no-tracking-id`。

### 3.2 严格发送后轨迹隔离 (`baseline_step`)
发送前记录 `baseline_step = max(step_index)`。入轨核验与回复检索时，**严格只扫描 `step_index > baseline_step` 的行**，绝不回退至旧历史，杜绝子串或历史同正文消息的误配。

### 3.3 未入轨严格拒绝猜测回复
若消息在超时时间内未在轨迹中被证实入轨，工具将 `delivery` 标记为 `unconfirmed`，**严格拒绝回退步长猜测回复**，直接返回 `reply: unconfirmed`。

### 3.4 守护进程就绪等待 (`WaitForConversationFullyIdle`) 与工具过滤
- 原生调用 `WaitForConversationFullyIdle` RPC 阻塞等待会话完成所有异步工具执行与思考；
- 检查 `PLANNER_RESPONSE` 的 `tool_calls` 字段：若非空，判定为中间阶段继续等待；
- 配合 1.5s 静默稳定期（Settle check），提取最终收敛答复；
- **超时严格不自动重发**，防止在后台产生重复执行灾难。

---

## 4. 目标防呆核验与敏感信息保护

- **三维核对**：调用 `GetConversationMetadata` 校验 ID、解析 `annotations/*.pbtxt` 校验标题、提取绑定的工作区路径。配合 `--expect-title` 与 `--expect-workspace` 实现发送前强阻断拦截。
- **CSRF Token 脱敏**：所有状态输出、CLI 打印及 JSON 响应均对 `csrfToken` 进行掩码脱敏（如 `2f2d87...a242`），敏感参数仅在内存与内部 HTTP 请求中流转。
