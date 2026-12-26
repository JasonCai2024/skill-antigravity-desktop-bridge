---
name: skill-antigravity-desktop-bridge
description: 向运行在 Windows 上的 AntiGravity 桌面版 (Desktop / Electron) 已有会话直接发送普通用户身份消息、拉起新会话并捕获最终答复。基于桌面版后台守护进程 Language Server 的 Connect-RPC 与 agentapi 通道，具备原生普通用户身份 (USER_EXPLICIT / USER_INPUT)、客户端唯一 UUID 追踪标签、严格发送后轨迹隔离与守护进程级原生就绪等待能力。适用于外部智能体对 AntiGravity 桌面版的无头任务调度与多智能体协同。
disable-model-invocation: false
user-invocable: true
argument-hint: [action, session_id, prompt]
---

# Skill AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

## 概述 (Overview)

本技能专为**外部智能体向运行中的 AntiGravity 桌面版（Desktop / Electron）已有会话派发任务与协同交互**设计。

### 核心突破与协议实现
1. **原生普通用户身份（USER_EXPLICIT / USER_INPUT）**：
   - 突破性支持通过语言服务内部官方 Connect-RPC 接口（`SendUserCascadeMessage`）向**已有桌面会话**注入消息；
   - 接收端轨迹（`transcript.jsonl`）中记录为 `source: "USER_EXPLICIT"`, `type: "USER_INPUT"`，正文包装在 `<USER_REQUEST>` 标签中；
   - **与用户在桌面端聊天输入框键入并回车完全等价**：无任何系统免责声明（No system disclaimer）、无系统级身份标记（No `sender: system`），模型 100% 作为普通用户需求执行。
2. **唯一客户端追踪标识（Concurrency-Safe UUID Tracking）**：
   - 自动为每条消息生成 UUID 并追加唯一追踪标签 `<!-- agy-msg-id: <uuid> -->`（HTML 注释格式，不影响模型阅读，亦可通过 `--no-tracking-id` 关闭）；
   - 彻底解决并发交错、同正文重复发送场景下的消息归属误认问题。
3. **严格发送后轨迹隔离（Strict Baseline Trajectory Isolation）**：
   - 发送前记录基线步长 `baseline_step`，检索入轨时严格限定 `step_index > baseline_step`，绝不回退扫描历史旧步骤；
   - 若消息未能在规定时间内入轨，明确报告 `delivery: unconfirmed`，**严格拒绝回退步长猜测回复**。
4. **守护进程级原生就绪等待（Native Idle Synchronization & Final Reply Detection）**：
   - 调用官方 `WaitForConversationFullyIdle` RPC 阻塞等待模型及工具链收敛；
   - 严格排除中间工具调用步骤（`tool_calls` 非空则判定为中间状态）；
   - 稳定期核验（Settle check）确保多轮工具交互彻底完成；
   - **超时防重发策略**：超时如实报告未确认，**严格禁止自动重发**。
5. **目标三维前置核查防呆**：
   - 发送前核验 Session ID、标题与绑定工作区；
   - 支持 `--expect-title` 与 `--expect-workspace` 强拦截校验，杜绝误操作。
6. **安全脱敏防护**：
   - 自动脱敏后台 CSRF 鉴权令牌，杜绝凭据外泄。

---

## 核心脚本与文档位置

- 桥接主脚本：[desktop_bridge.py](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/scripts/desktop_bridge.py)
- 协议深度指南：[agentapi-protocol-guide.md](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/references/agentapi-protocol-guide.md)

---

## 使用方法 (Usage)

### 1. 探查桌面端守护进程与活跃会话 (`discover`)

快速检查当前桌面版是否启动、LS 端口及最近的活跃会话：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" discover
```

### 2. 前置核查指定桌面会话元数据 (`metadata`)

查看目标会话所绑定的工作区目录、创建时间、标题与项目 ID（支持防呆校验）：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" metadata "<conversation_id>" --expect-workspace="ForAgent"
```

### 3. 以普通用户身份向已有会话发送消息 (`send`)

#### (1) 默认发送（普通用户身份 + UUID 唯一追踪 + 入轨校验）
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send `
  -s "<conversation_id>" `
  -p "请分析当前模块的代码质量" `
  --expect-workspace="ForAgent"
```

#### (2) 长篇复杂任务指令投递（推荐：文件模式 `--prompt-file` 或 `-p @filepath`）
针对多行、包含引号或格式复杂的长篇工作指示，推荐先将指示写入临时文件，避免命令行转义错误：
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send `
  -s "<conversation_id>" `
  --prompt-file="temp_task_prompt.md" `
  --expect-workspace="数据标注"
```

#### (3) 发送并等待模型产出最终回复 (`--wait`)
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "请重构当前目录下的工具脚本" \
  --expect-title="模块开发" \
  --wait --timeout 60
```

#### (3) 纯净模式发送 (`--no-tracking-id`)
若不需要附加 `<!-- agy-msg-id: ... -->` 注释标签：
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "纯净提示词正文" \
  --no-tracking-id
```

#### (4) 切换为系统消息通道 (`--as-system`)
若需要以系统守护进程身份发送系统通知：
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send \
  -s "<conversation_id>" \
  -p "系统构建完成通知" \
  --as-system --title="构建通知"
```

### 4. 在桌面版拉起新会话并指派任务 (`new`)

```powershell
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

## 退出状态码契约

| 状态码 | 含义 | 排查建议 |
| :---: | :--- | :--- |
| **0** | 成功 | 消息成功入队、通过校验或成功获取数据 |
| **1** | 目标校验失败 / 参数错误 | 会话不存在、标题/工作区不匹配（防呆拦截）、桌面端未启动 |
| **2** | 送达校验失败 / 超时 | 消息未在规定时间内被会话轨迹记录 |
