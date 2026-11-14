---
name: skill-antigravity-desktop-bridge
description: 向运行在 Windows 上的 AntiGravity 桌面版 (Desktop / Electron) 会话发送消息、拉起新会话并捕获响应。基于桌面版后台守护进程 Language Server 的官方 agentapi RPC 通道，具备前置存在性核验、消息队列落盘流转校验与回复监听能力。适用于外部智能体对 AntiGravity 桌面版的无头任务调度与多智能体协同。
disable-model-invocation: false
user-invocable: true
argument-hint: [action, session_id, prompt]
---

# Skill AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)

## 概述 (Overview)

本技能专为**外部智能体向 AntiGravity 桌面版（Desktop / Electron）派发任务与协同交互**设计。

与针对命令行终端模拟器的 `skill-antigravity-cli-bridge`（TUI 窗口按键模拟）不同，本技能基于桌面版后台 Language Server 守护进程内置的**官方原生 `agentapi` RPC 接口**：
1. **纯后台无头通信**：无需获取窗口焦点、不依赖终端模拟器输入框、不触发屏幕按键模拟，以系统级身份（`sender: "system"`）将提示词注入目标会话；
2. **前置存在性防呆校验**：在投递前通过 `get-conversation-metadata` 严格核验目标会话是否存在，彻底杜绝向无效 ID 投递产生孤立垃圾文件；
3. **消息队列真送达校验**：监控 `messages/undelivered/` 队列与 `messages/<msgid>.json` 落盘及 `read.json` 消费状态，精准识别投递结果；
4. **原生多模型新会话开辟**：支持通过 `new-conversation` 在桌面版动态开辟新会话，支持指定模型档位（`flash_lite` / `flash` / `pro`）与标题；
5. **端到端回复等待**：支持 `--wait` 自动挂起并流式读取桌面版智能体在 `transcript.jsonl` 中生成的最终回复。

---

## 核心脚本位置

- 桥接主脚本：[desktop_bridge.py](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/scripts/desktop_bridge.py)
- 协议指南：[agentapi-protocol-guide.md](file:///E:/BaiduSyncdisk/WorkSpace/ForAgent/SKILLS-编程基础/skill-antigravity-desktop-bridge/references/agentapi-protocol-guide.md)

---

## 使用方法 (Usage)

### 1. 探查桌面端守护进程与活跃会话 (`discover`)

在调度前，快速检查当前桌面版是否启动、LS 端口及最近的活跃会话：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" discover
```

### 2. 查询指定桌面会话元数据 (`metadata`)

查看目标会话所绑定的工作区目录、创建时间与项目 ID：

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" metadata "<conversation_id>"
```

### 3. 向桌面版会话发送提示词 (`send`)

#### (1) 发送并自动校验送达 (默认开启队列落盘比对)
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send -s "<conversation_id>" -p "请分析当前模块的代码覆盖率"
```

#### (2) 发送并等待桌面端回复 (`--wait`)
```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" send -s "<conversation_id>" -p "请重构当前目录下的工具脚本" --wait --timeout 90
```

### 4. 在桌面版拉起新会话并指派任务 (`new`)

直接在桌面版创建独立的新任务会话，无需依赖人工在 GUI 点按“新建会话”：

```powershell
# 使用默认模型
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" new -p "帮我审查最新策略代码" --title="代码审查任务"

# 指定 Pro 强推理模型
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" new -p "进行深度数学建模分析" --model=pro --title="数学建模"
```

### 5. 回读桌面会话最新回复 (`read-reply`)

```powershell
python "E:\BaiduSyncdisk\WorkSpace\ForAgent\SKILLS-编程基础\skill-antigravity-desktop-bridge\scripts\desktop_bridge.py" read-reply -s "<conversation_id>"
```

---

## 退出状态码契约

| 状态码 | 含义 | 排查建议 |
| :---: | :--- | :--- |
| **0** | 成功 | 消息成功入队、通过校验或成功获取数据 |
| **1** | 常规参数/配置错误 | 目标会话不存在、桌面端未启动、参数缺失 |
| **2** | 送达校验失败/超时 | 消息在规定时间内未能成功写入队列或落盘失败 |
