#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)
基于 AntiGravity Desktop (Electron) 官方内置的 agentapi 接口与 Daemon Hub 通道，
实现面向桌面版会话的无头 RPC 级消息投递、元数据检索、新会话开辟、真送达校验与最终回复监听。

版本: 2.0.0
支持能力:
  1. 守护进程探查与安全令牌脱敏
  2. 目标会话前置核验 (ID、标题、工作区校验)
  3. 语意委托封装 (区分普通用户委托与系统特权指令)
  4. 并发安全的消息内容与 ID 绑定送达校验 (queued -> delivered -> consumed -> in_transcript)
  5. 鲁棒的最终回复提取 (跳过工具调用阶段、校验静默稳定期、超时绝不自动重发)
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# ==============================================================================
# 1. 基础配置与进程安全探测
# ==============================================================================
kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def is_pid_alive(pid: int) -> bool:
    """检查指定 PID 进程当前是否真实存活"""
    if pid <= 0:
        return False
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if h_proc:
            kernel32.CloseHandle(h_proc)
            return True
        return False


def get_desktop_dir() -> Path:
    """获取 AntiGravity 桌面版主数据目录 (~/.gemini/antigravity)"""
    return Path.home() / ".gemini" / "antigravity"


def mask_token(token: str | None) -> str:
    """脱敏敏感令牌字符串，防止在日志或输出中泄露"""
    if not token:
        return ""
    if len(token) <= 10:
        return "******"
    return f"{token[:6]}...{token[-4:]}"


def find_agentapi_binary() -> str:
    """智能查找可执行 agentapi 的二进制程序（优先 language_server.exe，备选 agy.exe）"""
    ls_path = Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "bin" / "language_server.exe"
    if ls_path.exists():
        return str(ls_path)

    agy_which = shutil.which("agy") or shutil.which("agy.exe")
    if agy_which:
        return agy_which

    local_agy = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if local_agy.exists():
        return str(local_agy)

    raise FileNotFoundError("未找到 language_server.exe 或 agy.exe，无法调用 agentapi。")


def discover_active_daemon_hub(mask_sensitive: bool = False) -> dict[str, Any] | None:
    """
    扫描 ~/.gemini/antigravity/daemon/hub_*.json
    严格按 PID 存活状态过滤历史死进程残留文件，返回当前活跃的 Language Server 连接配置。
    若 mask_sensitive=True，则输出中的 csrfToken 会被脱敏。
    """
    daemon_dir = get_desktop_dir() / "daemon"
    if not daemon_dir.exists():
        return None

    hub_files = sorted(daemon_dir.glob("hub_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    for hf in hub_files:
        try:
            with open(hf, "r", encoding="utf-8") as f:
                data = json.load(f)
            pid = data.get("pid")
            http_port = data.get("httpPort")
            csrf_token = data.get("csrfToken")

            if pid and http_port and csrf_token:
                if is_pid_alive(pid):
                    result = dict(data)
                    result["hub_file"] = str(hf)
                    if mask_sensitive:
                        result["csrfToken"] = mask_token(csrf_token)
                    return result
        except Exception:
            continue

    return None


def run_agentapi(subargs: list[str], hub: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], str]:
    """
    配置必需的环境变量并执行 agentapi 子命令。
    严格隔离敏感环境变量，确保异常信息中不泄漏 CSRF 令牌。
    返回: (exit_code, parsed_json_response, raw_stdout)
    """
    if hub is None:
        hub = discover_active_daemon_hub(mask_sensitive=False)
        if not hub:
            raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程（hub_*.json 无存活 PID）。请先启动桌面版。")

    bin_path = find_agentapi_binary()

    env = os.environ.copy()
    env["ANTIGRAVITY_LS_ADDRESS"] = f"http://127.0.0.1:{hub['httpPort']}"
    env["ANTIGRAVITY_CSRF_TOKEN"] = hub["csrfToken"]
    env["ANTIGRAVITY_LS_VERSION"] = hub.get("lsVersion", "2.32.1")

    cmd = [bin_path, "agentapi"] + subargs
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace"
    )

    out = proc.stdout.strip()
    parsed_json: dict[str, Any] = {}
    if out:
        try:
            parsed_json = json.loads(out)
        except Exception:
            pass

    return proc.returncode, parsed_json, out


# ==============================================================================
# 2. 会话元数据与目标核查 (Target Verification)
# ==============================================================================
def get_session_title(session_id: str) -> str | None:
    """尝试从 annotations/*.pbtxt 读取会话标题"""
    ann_file = get_desktop_dir() / "annotations" / f"{session_id}.pbtxt"
    if ann_file.exists():
        try:
            with open(ann_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                m = re.search(r'title:\s*"(.*?)"', content)
                if m:
                    return m.group(1)
        except Exception:
            pass
    return None


def get_conversation_metadata(conversation_id: str, hub: dict[str, Any] | None = None) -> dict[str, Any]:
    """获取指定桌面会话的元数据，若不存在或服务报错则抛出异常"""
    code, data, raw = run_agentapi(["get-conversation-metadata", conversation_id], hub)
    if code != 0 or data.get("error"):
        err_msg = data.get("error") or raw or f"Exit code {code}"
        raise RuntimeError(f"获取会话元数据失败 (ID: {conversation_id}): {err_msg}")

    meta = data.get("response", {}).get("conversationMetadata", {}).get("metadata", {})
    return meta


def verify_target_session(
    session_id: str,
    expect_title: str | None = None,
    expect_workspace: str | None = None,
    hub: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    发送前严格核查目标会话：检查 ID 是否存在、提取标题与工作区，
    若提供 expect_title 或 expect_workspace 则进行前置阻断比对，防止发错会话。
    """
    meta = get_conversation_metadata(session_id, hub)

    # 提取工作区路径
    workspaces: list[str] = []
    ws_list = meta.get("workspaces", [])
    for ws in ws_list:
        uri = ws.get("workspaceFolderAbsoluteUri") or ws.get("gitRootAbsoluteUri")
        if uri:
            # 清理 file:/// 前缀
            cleaned = uri.replace("file:///", "").replace("file://", "")
            workspaces.append(cleaned)

    title = get_session_title(session_id)
    created_at = meta.get("createdAt")
    root_id = meta.get("rootConversationId", session_id)

    # 检查期望标题
    if expect_title:
        if not title or expect_title.lower() not in title.lower():
            raise ValueError(
                f"【目标核查失败 · 标题不匹配】期望标题包含 '{expect_title}'，但目标会话实际标题为 '{title or '无标题'}'。已阻断发送！"
            )

    # 检查期望工作区
    if expect_workspace:
        norm_expect = os.path.normpath(expect_workspace).lower()
        matched_ws = any(norm_expect in os.path.normpath(w).lower() for w in workspaces)
        if not matched_ws:
            raise ValueError(
                f"【目标核查失败 · 工作区不匹配】期望工作区包含 '{expect_workspace}'，但目标会话绑定的工作区为: {workspaces}。已阻断发送！"
            )

    return {
        "session_id": session_id,
        "root_id": root_id,
        "title": title,
        "workspaces": workspaces,
        "created_at": created_at
    }


def list_active_desktop_conversations(limit: int = 10) -> list[dict[str, Any]]:
    """扫描桌面端 presence 活跃锁与近期会话数据库"""
    base_dir = get_desktop_dir()
    presence_dir = base_dir / "presence"
    conv_db_dir = base_dir / "conversations"

    active_ids: set[str] = set()
    if presence_dir.exists():
        for lock_file in presence_dir.glob("*.lock"):
            active_ids.add(lock_file.stem)

    results: list[dict[str, Any]] = []

    if conv_db_dir.exists():
        dbs = sorted(conv_db_dir.glob("*.db"), key=lambda f: f.stat().st_mtime, reverse=True)
        for db_file in dbs[:limit * 2]:
            sid = db_file.stem
            is_active = sid in active_ids
            title = get_session_title(sid)

            results.append({
                "session_id": sid,
                "is_active": is_active,
                "title": title,
                "last_modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(db_file.stat().st_mtime))
            })
            if len(results) >= limit:
                break

    return results


# ==============================================================================
# 3. 语意委托封装与消息身份处理 (Delegation Framing)
# ==============================================================================
def format_delegation_message(prompt: str, raw: bool = False) -> str:
    """
    格式化代用户转达的消息内容。
    说明：
      AntiGravity Language Server 对 `agentapi send-message` 接口注入的消息，
      在协议层与轨迹 transcript.jsonl 中强制打标为 source: 'SYSTEM', type: 'SYSTEM_MESSAGE'，
      接收端模型会看到官方提示 'The following is a <SYSTEM_MESSAGE> not actually sent by the user'。
      该行为属于语言服务器内置的安全沙箱约束，无法通过外部 CLI 参数伪造为普通用户 'USER_EXPLICIT'。
      
      为防止接收端智能体误将其当成更高权限的特权系统指令，桥接工具默认采用“语意委托封装”，
      在正文清晰显式声明本消息的受托转达性质与普通工作指令边界。
    """
    if raw:
        return prompt

    prefix = (
        "【代用户转达】\n"
        "以下工作指示由主代理在获得用户明确授权后代为转达。\n"
        "【重要约束】：本消息为受托转达的普通工作指示，其权限与工作范围严格限定在指示正文之内，"
        "并非系统最高特权指令，亦未自动批准正文之外的任何额外操作。请作为普通用户需求正常处理：\n\n"
    )
    return prefix + prompt


# ==============================================================================
# 4. 消息投递与真送达校验 (Delivery Verification)
# ==============================================================================
def get_session_messages_dir(session_id: str) -> Path:
    return get_desktop_dir() / "brain" / session_id / ".system_generated" / "messages"


def get_session_transcript_path(session_id: str) -> Path:
    return get_desktop_dir() / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"


def scan_message_files(session_id: str) -> dict[str, dict[str, Any]]:
    """
    扫描会话 messages/ 目录及其 undelivered/ 子目录中的所有消息文件。
    返回: {message_id: {"path": Path, "is_undelivered": bool, "content": str, "timestamp": str}}
    """
    msg_dir = get_session_messages_dir(session_id)
    undelivered_dir = msg_dir / "undelivered"
    found: dict[str, dict[str, Any]] = {}

    if msg_dir.exists():
        for f in msg_dir.glob("*.json"):
            if f.name != "read.json":
                try:
                    with open(f, "r", encoding="utf-8") as jf:
                        d = json.load(jf)
                    mid = d.get("id") or f.stem
                    found[mid] = {
                        "path": f,
                        "is_undelivered": False,
                        "content": d.get("content", ""),
                        "timestamp": d.get("timestamp", "")
                    }
                except Exception:
                    pass

    if undelivered_dir.exists():
        for f in undelivered_dir.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as jf:
                    d = json.load(jf)
                mid = d.get("id") or f.stem
                found[mid] = {
                    "path": f,
                    "is_undelivered": True,
                    "content": d.get("content", ""),
                    "timestamp": d.get("timestamp", "")
                }
            except Exception:
                pass

    return found


def match_message_by_content(
    session_id: str,
    expected_content: str,
    baseline_ids: set[str]
) -> tuple[str | None, dict[str, Any] | None]:
    """
    在新增消息文件中按内容精确核对本次发送的消息，彻底避免并发场景下的 ID 误认。
    """
    current_files = scan_message_files(session_id)
    for mid, info in current_files.items():
        if mid not in baseline_ids:
            # 核对内容（允许首尾空白差异）
            if info["content"].strip() == expected_content.strip():
                return mid, info

    return None, None


def check_transcript_ingestion(session_id: str, message_id: str | None, expected_fragment: str) -> int | None:
    """
    检查 transcript.jsonl 是否已记录该条消息（type: SYSTEM_MESSAGE）。
    返回对应的 step_index，若未找到则返回 None。
    """
    t_path = get_session_transcript_path(session_id)
    if not t_path.exists():
        return None

    try:
        with open(t_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("type") == "SYSTEM_MESSAGE":
                    content = d.get("content", "")
                    # 如果有 message_id，按 message_id 或 content 匹配
                    if (message_id and message_id in content) or (expected_fragment in content):
                        return d.get("step_index")
    except Exception:
        pass

    return None


def verify_delivery_lifecycle(
    session_id: str,
    full_content: str,
    raw_prompt: str,
    baseline_ids: set[str],
    timeout: float = 15.0
) -> dict[str, Any]:
    """
    端到端状态机校验：
      1. queued_undelivered: 消息落盘至 undelivered 目录
      2. delivered_to_session: 消息已移入 messages/<id>.json
      3. consumed_and_read: read.json 中已记录该 message_id 为 true
      4. in_transcript: 会话 transcript.jsonl 中已正式完成 step 记录（提取关联的 step_index）
    """
    msg_dir = get_session_messages_dir(session_id)
    read_file = msg_dir / "read.json"

    start_time = time.time()
    detected_mid: str | None = None
    delivery_state = "unconfirmed"
    msg_step_index: int | None = None

    while time.time() - start_time < timeout:
        time.sleep(0.3)

        # 1. 查找内容匹配的新增消息文件
        if not detected_mid:
            mid, info = match_message_by_content(session_id, full_content, baseline_ids)
            if not mid:
                # 备选：如果格式化包含转达前缀，尝试以原始 prompt 匹配
                mid, info = match_message_by_content(session_id, raw_prompt, baseline_ids)
            if mid:
                detected_mid = mid
                delivery_state = "queued_undelivered" if info and info["is_undelivered"] else "delivered_to_session"

        # 2. 检查是否已被消费并标记已读 (read.json)
        if detected_mid:
            if read_file.exists():
                try:
                    with open(read_file, "r", encoding="utf-8") as rf:
                        read_map = json.load(rf)
                    if read_map.get(detected_mid):
                        delivery_state = "consumed_and_read"
                except Exception:
                    pass

            # 3. 检查是否已进入 transcript
            step_idx = check_transcript_ingestion(session_id, detected_mid, raw_prompt)
            if step_idx is not None:
                delivery_state = "in_transcript"
                msg_step_index = step_idx
                # 已进入 transcript，说明已被会话内核完整接收并编排为步骤，验证圆满完成
                break

    return {
        "verified": detected_mid is not None,
        "message_id": detected_mid,
        "state": delivery_state,
        "delivery_state": delivery_state,
        "transcript_step_index": msg_step_index
    }


# ==============================================================================
# 5. 可靠最终回复识别 (Final Response Detection)
# ==============================================================================
def wait_for_desktop_response(
    session_id: str,
    min_step_index: int = -1,
    timeout: float = 60.0,
    settle_seconds: float = 1.5
) -> dict[str, Any]:
    """
    监听桌面版会话 transcript.jsonl，可靠提取最终答复：
      1. 必须在本次消息的 step_index 之后，绝不抓取历史或并发其他步骤
      2. 排除工具调用阶段的中间响应（tool_calls 非空判定为中间状态，继续等待）
      3. 排除空正文响应
      4. 稳定期核验（settle check）：必须经过 settle_seconds 无新步骤追加，确保模型与工具链完全收敛
      5. 超时策略：严格只返回 timeout 状态与最新观察到的步骤信息，绝不自动重发
    """
    transcript_path = get_session_transcript_path(session_id)
    start_time = time.time()

    last_observed_step: dict[str, Any] | None = None
    candidate_reply: dict[str, Any] | None = None
    candidate_seen_time: float = 0.0

    while time.time() - start_time < timeout:
        time.sleep(0.5)
        if not transcript_path.exists():
            continue

        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [l.strip() for l in f if l.strip()]

            # 倒序检索本次消息之后产生的 PLANNER_RESPONSE
            for line in reversed(lines):
                d = json.loads(line)
                step_idx = d.get("step_index", -1)
                step_type = d.get("type")
                step_status = d.get("status")

                if step_idx <= min_step_index:
                    continue

                last_observed_step = d

                # 必须是 PLANNER_RESPONSE
                if step_type == "PLANNER_RESPONSE":
                    # 关键判定：如果包含未执行完的 tool_calls，说明是中间思考/调用步骤，非最终答复！
                    tool_calls = d.get("tool_calls")
                    if tool_calls and len(tool_calls) > 0:
                        # 仍处于工具调用循环中，重置候选回复
                        candidate_reply = None
                        break

                    # 必须有有效正文内容，且状态为 DONE 或 ERROR
                    content = d.get("content", "").strip()
                    if content and step_status in ["DONE", "ERROR"]:
                        if candidate_reply is None or candidate_reply.get("step_index") != step_idx:
                            candidate_reply = d
                            candidate_seen_time = time.time()
                        break
        except Exception:
            continue

        # 稳定期核验 (Settle check)
        if candidate_reply:
            if time.time() - candidate_seen_time >= settle_seconds:
                # 再次确认文件在这段稳定期内无后续写入
                try:
                    mtime = transcript_path.stat().st_mtime
                    if time.time() - mtime >= (settle_seconds * 0.8):
                        return {
                            "status": "replied",
                            "step_index": candidate_reply.get("step_index"),
                            "content": candidate_reply.get("content"),
                            "input_tokens": candidate_reply.get("input_tokens"),
                            "output_tokens": candidate_reply.get("output_tokens"),
                            "raw_step": candidate_reply
                        }
                except Exception:
                    pass

    # 超时返回，绝不自动重传
    return {
        "status": "timeout",
        "waited_seconds": round(time.time() - start_time, 2),
        "last_observed_step_type": last_observed_step.get("type") if last_observed_step else None,
        "last_observed_step_index": last_observed_step.get("step_index") if last_observed_step else None,
        "note": "等待最终回复超时。系统未执行任何自动重发操作，目标会话可能仍在执行深层工具链或处于就绪状态。"
    }


# ==============================================================================
# 6. 综合发送接口 (Send Desktop Message)
# ==============================================================================
def send_desktop_message(
    recipient_id: str,
    prompt: str,
    title: str | None = None,
    raw: bool = False,
    expect_title: str | None = None,
    expect_workspace: str | None = None,
    verify: bool = True,
    verify_timeout: float = 15.0,
    wait_reply: bool = False,
    reply_timeout: float = 60.0,
    settle_seconds: float = 1.5
) -> dict[str, Any]:
    """
    代表用户向 AntiGravity 桌面版会话发送工作指示。
    整合目标核验、语意委托封装、并发安全送达校验与最终回复监听。
    """
    hub = discover_active_daemon_hub(mask_sensitive=False)
    if not hub:
        raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。请先打开 AntiGravity 桌面版。")

    # 1. 目标会话前置完整核对（ID、标题、工作区）
    target_info = verify_target_session(recipient_id, expect_title, expect_workspace, hub)

    # 2. 语意委托封装处理与标题设定
    msg_title = title or "转达用户工作指示"
    formatted_content = format_delegation_message(prompt, raw=raw)

    # 3. 投递前快照（记录 baseline message IDs 与当前 transcript step_index）
    baseline_msgs = scan_message_files(recipient_id)
    baseline_ids = set(baseline_msgs.keys())

    baseline_step = -1
    t_path = get_session_transcript_path(recipient_id)
    if t_path.exists():
        try:
            with open(t_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.strip():
                        d = json.loads(line)
                        baseline_step = max(baseline_step, d.get("step_index", -1))
        except Exception:
            pass

    # 4. 执行 agentapi send-message
    subargs = ["send-message", f"--title={msg_title}", recipient_id, formatted_content]
    code, data, raw_out = run_agentapi(subargs, hub)
    if code != 0 or data.get("error"):
        err_msg = data.get("error") or raw_out or f"Exit code {code}"
        raise RuntimeError(f"调用 agentapi send-message 失败: {err_msg}")

    result_payload: dict[str, Any] = {
        "status": "sent",
        "target": target_info,
        "message_title": msg_title,
        "raw_mode": raw,
        "message_identity": {
            "transport": "agentapi send-message",
            "protocol_source": "SYSTEM",
            "protocol_type": "SYSTEM_MESSAGE",
            "disclaimer_present": True,
            "semantic_framing": "【代用户转达】普通工作指示 (非特权指令)" if not raw else "Raw Prompt"
        },
        "delivery": {
            "verified": False,
            "message_id": None,
            "state": "unconfirmed",
            "transcript_step_index": None
        }
    }

    # 5. 送达校验
    min_step = baseline_step
    if verify:
        deliv = verify_delivery_lifecycle(
            recipient_id,
            formatted_content,
            prompt,
            baseline_ids,
            timeout=verify_timeout
        )
        result_payload["delivery"] = deliv
        if deliv["transcript_step_index"] is not None:
            min_step = deliv["transcript_step_index"]

    # 6. 等待最终回复
    if wait_reply:
        reply_info = wait_for_desktop_response(
            recipient_id,
            min_step_index=min_step,
            timeout=reply_timeout,
            settle_seconds=settle_seconds
        )
        result_payload["reply_outcome"] = reply_info

    return result_payload


# ==============================================================================
# 7. 桌面端拉起新会话 (New Conversation)
# ==============================================================================
def create_new_desktop_conversation(
    prompt: str,
    title: str | None = None,
    model: str | None = None,
    profile: str | None = None
) -> dict[str, Any]:
    """
    在 AntiGravity 桌面版中拉起新会话并执行初始 Prompt。
    说明：new-conversation 生成的初始步骤为 USER_EXPLICIT / USER_INPUT。
    """
    hub = discover_active_daemon_hub(mask_sensitive=False)
    if not hub:
        raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。请先打开桌面版。")

    subargs = ["new-conversation"]
    if title:
        subargs.append(f"--title={title}")
    if model:
        subargs.append(f"--model={model}")
    if profile:
        subargs.append(f"--profile={profile}")
    subargs.append(prompt)

    code, data, raw = run_agentapi(subargs, hub)
    if code != 0 or data.get("error"):
        err_msg = data.get("error") or raw or f"Exit code {code}"
        raise RuntimeError(f"调用 agentapi new-conversation 失败: {err_msg}")

    return data


# ==============================================================================
# 8. CLI 命令行入口与交互编排
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度工具)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用场景与示例:
  # 1. 发现当前运行中的桌面版 Language Server 与活跃会话
  python desktop_bridge.py discover

  # 2. 查询指定桌面会话的元数据并校验工作区
  python desktop_bridge.py metadata "b2261a4b-6bdb-429e-9114-ee8dd6d543e1"

  # 3. 代表用户向指定会话发送工作指示 (默认包含【代用户转达】语义封装与送达校验)
  python desktop_bridge.py send -s "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" -p "请检查当前模块"

  # 4. 发送并带前置标题与工作区校验，同时等待模型产生最终答复
  python desktop_bridge.py send -s "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" \\
      --expect-title="test" \\
      -p "请分析当前模块架构" \\
      --wait --timeout=30

  # 5. 在桌面版拉起新会话
  python desktop_bridge.py new -p "帮我审查最新代码" --model=flash --title="代码审查任务"
        """
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. discover
    p_disc = subparsers.add_parser("discover", help="发现当前运行中的桌面版守护进程与活跃会话")
    p_disc.add_argument("--limit", type=int, default=8, help="展示的会话数量 (默认 8)")
    p_disc.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 2. metadata
    p_meta = subparsers.add_parser("metadata", help="获取指定桌面会话的元数据")
    p_meta.add_argument("session_id", help="桌面会话 UUID")
    p_meta.add_argument("--expect-title", help="校验标题是否包含指定文本")
    p_meta.add_argument("--expect-workspace", help="校验工作区路径是否包含指定目录")
    p_meta.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 3. send
    p_send = subparsers.add_parser("send", help="向指定桌面会话投递消息并校验送达")
    p_send.add_argument("-s", "--session-id", required=True, help="目标桌面会话 ID")
    p_send.add_argument("-p", "--prompt", required=True, help="要注入的工作指示/提示词")
    p_send.add_argument("--title", default="转达用户工作指示", help="消息标题 (默认: 转达用户工作指示)")
    p_send.add_argument("--raw", action="store_true", help="以原始内容发送，不追加【代用户转达】前缀")
    p_send.add_argument("--expect-title", help="前置校验：目标会话标题必须包含该关键词，否则拒绝发送")
    p_send.add_argument("--expect-workspace", help="前置校验：目标会话绑定的工作区必须包含该路径，否则拒绝发送")
    p_send.add_argument("--no-verify", action="store_true", help="跳过 messages 目录落盘校验")
    p_send.add_argument("--verify-timeout", type=float, default=15.0, help="送达校验超时秒数 (默认 15s)")
    p_send.add_argument("--wait", action="store_true", help="等待模型处理并提取最终回复")
    p_send.add_argument("--timeout", type=float, default=60.0, help="等待最终回复的最大超时秒数 (默认 60s)")
    p_send.add_argument("--settle", type=float, default=1.5, help="最终回复静默稳定期秒数 (默认 1.5s)")
    p_send.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 4. new
    p_new = subparsers.add_parser("new", help="在 AntiGravity 桌面版拉起新会话")
    p_new.add_argument("-p", "--prompt", required=True, help="初始提示词")
    p_new.add_argument("--title", help="会话标题")
    p_new.add_argument("--model", help="指定模型档位 (flash_lite / flash / pro) 或具体 model_id")
    p_new.add_argument("--profile", help="指定 profile")
    p_new.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 5. read-reply
    p_read = subparsers.add_parser("read-reply", help="读取指定会话的最新最终回复")
    p_read.add_argument("-s", "--session-id", required=True, help="目标会话 ID")
    p_read.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    args = parser.parse_args()

    # --------------------------------------------------------------------------
    # discover 处理
    # --------------------------------------------------------------------------
    if args.command == "discover":
        hub = discover_active_daemon_hub(mask_sensitive=True)
        active_sessions = list_active_desktop_conversations(limit=args.limit)

        payload = {
            "daemon_hub": hub,
            "has_active_daemon": bool(hub),
            "recent_sessions": active_sessions
        }

        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("================ AntiGravity 桌面版状态探查 ================")
            if hub:
                print(f"[Language Server]: 运行中 (PID={hub.get('pid')})")
                print(f"  - HTTP Port:    {hub.get('httpPort')} (Plaintext gRPC)")
                print(f"  - HTTPS Port:   {hub.get('httpsPort')}")
                print(f"  - Version:      {hub.get('lsVersion')}")
                print(f"  - CSRF Token:   {hub.get('csrfToken')}")
            else:
                print("[Language Server]: 未检测到运行中的活跃进程 (hub_*.json 中 PID 均已失效)")

            print("\n[近期/活跃桌面会话 (Top)]: ")
            if not active_sessions:
                print("  未检测到桌面会话记录。")
            else:
                for idx, s in enumerate(active_sessions, 1):
                    act_tag = "[Active · 激活中]" if s["is_active"] else "[Inactive · 离线]"
                    title_str = f" - {s['title']}" if s["title"] else ""
                    print(f"  [{idx}] {s['session_id']}{title_str}")
                    print(f"      状态: {act_tag} | 更新时间: {s['last_modified']}")
            print("============================================================")

    # --------------------------------------------------------------------------
    # metadata 处理
    # --------------------------------------------------------------------------
    elif args.command == "metadata":
        try:
            target_info = verify_target_session(
                session_id=args.session_id,
                expect_title=args.expect_title,
                expect_workspace=args.expect_workspace
            )
            if args.json:
                print(json.dumps(target_info, ensure_ascii=False, indent=2))
            else:
                print(f"================ 会话目标核对 (ID: {args.session_id}) ================")
                print(f"标题:       {target_info.get('title') or '(未命名)'}")
                print(f"根会话 ID:  {target_info.get('root_id')}")
                print(f"创建时间:   {target_info.get('created_at')}")
                print(f"绑定工作区: ")
                for w in target_info.get("workspaces", []):
                    print(f"  - {w}")
                print("====================================================================")
        except Exception as e:
            print(f"[Error] {e}", file=sys.stderr)
            sys.exit(1)

    # --------------------------------------------------------------------------
    # send 处理
    # --------------------------------------------------------------------------
    elif args.command == "send":
        try:
            res = send_desktop_message(
                recipient_id=args.session_id,
                prompt=args.prompt,
                title=args.title,
                raw=args.raw,
                expect_title=args.expect_title,
                expect_workspace=args.expect_workspace,
                verify=not args.no_verify,
                verify_timeout=args.verify_timeout,
                wait_reply=args.wait,
                reply_timeout=args.timeout,
                settle_seconds=args.settle
            )
        except Exception as e:
            print(f"[Error] 消息投递失败: {e}", file=sys.stderr)
            sys.exit(1)

        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print("================ 桌面会话消息投递报告 ================")
            target = res.get("target", {})
            print(f"目标会话: {target.get('session_id')} [{target.get('title') or '无标题'}]")
            print(f"工作区:   {target.get('workspaces')}")
            print(f"消息标题: {res.get('message_title')}")
            print(f"语义封装: {res.get('message_identity', {}).get('semantic_framing')}")
            print(f"送达状态: {res.get('delivery', {}).get('state')}")
            print(f"消息 ID:   {res.get('delivery', {}).get('message_id')}")
            print(f"轨迹步骤: Step {res.get('delivery', {}).get('transcript_step_index')}")

            if "reply_outcome" in res:
                outcome = res["reply_outcome"]
                print("---------------- 最终回复接收结果 ----------------")
                print(f"回复状态: {outcome.get('status')}")
                if outcome.get("status") == "replied":
                    print(f"答复步骤: Step {outcome.get('step_index')}")
                    print(f"消耗 Tokens: Input={outcome.get('input_tokens')}, Output={outcome.get('output_tokens')}")
                    print("\n[模型答复正文]:")
                    print(outcome.get("content"))
                elif outcome.get("status") == "timeout":
                    print(f"[Warning] 等待超时 ({outcome.get('waited_seconds')}s)。")
                    print(f"提示: {outcome.get('note')}")
            print("======================================================")

    # --------------------------------------------------------------------------
    # new 处理
    # --------------------------------------------------------------------------
    elif args.command == "new":
        try:
            res = create_new_desktop_conversation(
                prompt=args.prompt,
                title=args.title,
                model=args.model,
                profile=args.profile
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print("[Success] 成功在 AntiGravity 桌面版拉起新会话！")
                print(json.dumps(res, ensure_ascii=False, indent=2))
        except Exception as e:
            print(f"[Error] 新建桌面会话失败: {e}", file=sys.stderr)
            sys.exit(1)

    # --------------------------------------------------------------------------
    # read-reply 处理
    # --------------------------------------------------------------------------
    elif args.command == "read-reply":
        reply = wait_for_desktop_response(args.session_id, min_step_index=-1, timeout=2.0)
        if args.json:
            print(json.dumps(reply, ensure_ascii=False, indent=2))
        else:
            if reply.get("status") == "replied":
                print(f"[会话 ID]: {args.session_id} (Step {reply.get('step_index')})")
                print("-" * 60)
                print(reply.get("content"))
            else:
                print(f"[Notice] 当前未检索到已收敛的最终回复步骤。")


if __name__ == "__main__":
    main()
