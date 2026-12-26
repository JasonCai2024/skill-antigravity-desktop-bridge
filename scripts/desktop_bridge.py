#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)
基于 AntiGravity Desktop (Electron) 后台 Language Server 守护进程的 Connect-RPC 与 agentapi 通道，
实现面向桌面版已有会话的真实普通用户身份消息写入、精准唯一追踪、真送达校验与最终回复监听。

版本: 3.0.0
核心突破与能力:
  1. 原生普通用户身份发送 (Connect-RPC SendUserCascadeMessage -> USER_EXPLICIT / USER_INPUT)
  2. 唯一客户端追踪标识 (UUID 追踪标签，彻底消除同正文并发冲突)
  3. 严格发送后轨迹隔离 (严格限定 step_index > baseline_step，杜绝匹配历史旧步骤)
  4. 守护进程级原生就绪等待 (WaitForConversationFullyIdle + 排除工具调用 + 静默稳定期)
  5. 目标三维核对防呆 (ID、标题、工作区前置拦截)
  6. 严格超时与防重发策略 (未入轨/未答复如实报告“未确认”，绝不自动重传)
  7. 敏感凭据脱敏防护 (CSRF 鉴权令牌全脱敏)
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
import urllib.error
import urllib.parse
import urllib.request
import uuid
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

    raise FileNotFoundError("未找到 language_server.exe 或 agy.exe。")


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


# ==============================================================================
# 2. 原生 Connect-RPC 客户端 (面向 LanguageServerService)
# ==============================================================================
def call_connect_rpc(
    method_name: str,
    payload: dict[str, Any],
    hub: dict[str, Any] | None = None,
    timeout: float = 30.0
) -> dict[str, Any]:
    """
    通过 HTTP POST 调用 LanguageServerService 的 Connect-RPC 接口。
    协议规范：
      - URL: http://127.0.0.1:<httpPort>/exa.language_server_pb.LanguageServerService/<method_name>
      - Header: X-Codeium-Csrf-Token: <csrfToken>, Connect-Protocol-Version: 1
      - Body: JSON
    """
    if hub is None:
        hub = discover_active_daemon_hub(mask_sensitive=False)
        if not hub:
            raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。请先打开桌面版。")

    url = f"http://127.0.0.1:{hub['httpPort']}/exa.language_server_pb.LanguageServerService/{method_name}"
    headers = {
        "Content-Type": "application/json",
        "X-Codeium-Csrf-Token": hub["csrfToken"],
        "Connect-Protocol-Version": "1"
    }
    data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data_bytes, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace")
            if not resp_body.strip():
                return {}
            return json.loads(resp_body)
    except urllib.error.HTTPError as e:
        err_text = e.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_text)
            err_msg = err_json.get("message") or err_text
        except Exception:
            err_msg = err_text
        raise RuntimeError(f"LanguageServerService/{method_name} 调用失败 (HTTP {e.code}): {err_msg}")
    except Exception as e:
        raise RuntimeError(f"LanguageServerService/{method_name} 网络/超时异常: {e}")


def run_agentapi(subargs: list[str], hub: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], str]:
    """备用 CLI 方式：调用 language_server.exe agentapi"""
    if hub is None:
        hub = discover_active_daemon_hub(mask_sensitive=False)
        if not hub:
            raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。")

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
# 3. 目标会话多维核验 (Target Verification)
# ==============================================================================
def get_session_title(session_id: str) -> str | None:
    """从 annotations/*.pbtxt 读取会话标题"""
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
    """通过 Connect-RPC 获取指定桌面会话的元数据"""
    data = call_connect_rpc("GetConversationMetadata", {"conversation_id": conversation_id}, hub=hub)
    meta = data.get("metadata", {})
    return meta


def _workspace_variants(value: str) -> set[str]:
    """
    生成工作区路径的等价形态集合。

    背景：会话工作区在底层 SQLite 中以 URL 编码形态存储（如
    `e:/.../%E7%A4%BE%E4%BA%A4%E5%AA%92%E4%BD%93`），而调用方（台账 / 人工输入）
    往往使用明文中文（如 `e:/.../社交媒体`）。历史实现直接做裸子串比对，
    导致中文工作区 100% 被误拦。此处对两侧同时生成「原始形态」与
    「URL 解码形态」两种写法，使明文与编码两种入参都能正确命中，
    与 skill-antigravity-session-locator 的解码匹配规则保持一致。
    """
    variants: set[str] = set()
    for raw in (value, urllib.parse.unquote(value)):
        raw = raw.strip()
        if raw:
            variants.add(os.path.normpath(raw).lower())
    return variants


def verify_target_session(
    session_id: str,
    expect_title: str | None = None,
    expect_workspace: str | None = None,
    hub: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    发送前严格三维核对目标会话：检查 ID 是否存在、提取标题与工作区。
    若提供 expect_title 或 expect_workspace 则进行前置阻断比对，防止误操作。
    """
    meta = get_conversation_metadata(session_id, hub)

    workspaces: list[str] = []
    ws_list = meta.get("workspaces", [])
    for ws in ws_list:
        uri = ws.get("workspaceFolderAbsoluteUri") or ws.get("gitRootAbsoluteUri")
        if uri:
            cleaned = uri.replace("file:///", "").replace("file://", "")
            workspaces.append(cleaned)

    title = get_session_title(session_id)
    created_at = meta.get("createdAt")
    root_id = meta.get("rootConversationId", session_id)

    if expect_title:
        if not title or expect_title.lower() not in title.lower():
            raise ValueError(
                f"【目标核查失败 · 标题不匹配】期望标题包含 '{expect_title}'，但目标会话实际标题为 '{title or '无标题'}'。已阻断发送！"
            )

    if expect_workspace:
        # 两侧均展开为「原始形态 + URL 解码形态」后再比对，
        # 避免明文中文工作区与底层 URL 编码形态互相误判。
        # 判定方向保持不变：期望路径必须是实际工作区的子路径（不得反向放宽）。
        expect_variants = _workspace_variants(expect_workspace)
        actual_variants: set[str] = set()
        for w in workspaces:
            actual_variants |= _workspace_variants(w)
        matched_ws = any(ev in av for ev in expect_variants for av in actual_variants)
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
# 4. 轨迹日志读取与精准送达核验 (Delivery Verification)
# ==============================================================================
def get_session_transcript_path(session_id: str) -> Path:
    return get_desktop_dir() / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"


def get_current_max_step_index(session_id: str) -> int:
    """获取当前会话 transcript.jsonl 中已存在的最大 step_index"""
    t_path = get_session_transcript_path(session_id)
    if not t_path.exists():
        return -1
    max_step = -1
    try:
        with open(t_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.strip():
                    d = json.loads(line)
                    max_step = max(max_step, d.get("step_index", -1))
    except Exception:
        pass
    return max_step


def verify_transcript_ingestion(
    session_id: str,
    tracking_tag: str | None,
    raw_prompt: str,
    baseline_step: int,
    expected_type: str = "USER_INPUT",
    timeout: float = 15.0
) -> tuple[bool, int | None, dict[str, Any] | None]:
    """
    在 transcript.jsonl 中严格限定从 baseline_step 之后检索本次消息的入轨记录。
    匹配依据：
      1. 若存在 tracking_tag，必须严格包含该唯一 tracking_tag (UUID)；
      2. 否则，精确匹配原始 prompt 文本；
      3. 排除所有 step_index <= baseline_step 的旧历史，杜绝误认旧步骤。
    返回: (verified, step_index, step_data)
    """
    t_path = get_session_transcript_path(session_id)
    start_time = time.time()

    while time.time() - start_time < timeout:
        time.sleep(0.3)
        if not t_path.exists():
            continue

        try:
            with open(t_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [l.strip() for l in f if l.strip()]

            for line in lines:
                d = json.loads(line)
                s_idx = d.get("step_index", -1)
                if s_idx <= baseline_step:
                    continue

                s_type = d.get("type")
                content = d.get("content", "")

                # 匹配指定类型 (USER_INPUT 或 SYSTEM_MESSAGE)
                if s_type == expected_type:
                    if tracking_tag and tracking_tag in content:
                        return True, s_idx, d
                    elif (not tracking_tag) and (raw_prompt in content):
                        return True, s_idx, d
        except Exception:
            continue

    return False, None, None


# ==============================================================================
# 5. 最终回复识别与防重发策略 (Final Response Detection)
# ==============================================================================
def wait_for_desktop_response(
    session_id: str,
    min_step_index: int,
    hub: dict[str, Any] | None = None,
    timeout: float = 60.0,
    settle_seconds: float = 1.5
) -> dict[str, Any]:
    """
    可靠提取本次消息对应的最终答复：
      1. 前置条件：必须获得有效的 min_step_index（本次输入消息在 transcript 中的实际 step_index）。
         若未入轨，直接返回“未确认”，严禁回退到发送前步数猜测回复。
      2. 守护进程就绪等待：调用 WaitForConversationFullyIdle 阻塞等待模型与工具链完全收敛。
      3. 中间步骤排除：检查 PLANNER_RESPONSE 的 tool_calls 字段，若非空判定为中间工具调用阶段，继续等待。
      4. 排除空正文或非 DONE/ERROR 状态。
      5. 静默稳定期（Settle check）：文件维持稳定 settle_seconds 秒后交付。
      6. 超时策略：如实报告“未确认（超时）”，严格禁止任何自动重发。
    """
    if min_step_index < 0:
        return {
            "status": "unconfirmed",
            "reason": "本次消息尚未被证实成功入轨，无法安全关联后续回复。",
            "content": None
        }

    # 1. 尝试调用原生 WaitForConversationFullyIdle (若失败则走本地轮询备选)
    t_start = time.time()
    try:
        call_connect_rpc(
            "WaitForConversationFullyIdle",
            {"conversation_id": session_id},
            hub=hub,
            timeout=timeout
        )
    except Exception:
        pass

    transcript_path = get_session_transcript_path(session_id)
    last_observed_step: dict[str, Any] | None = None
    candidate_reply: dict[str, Any] | None = None
    candidate_seen_time: float = 0.0

    while time.time() - t_start < timeout:
        time.sleep(0.4)
        if not transcript_path.exists():
            continue

        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [l.strip() for l in f if l.strip()]

            # 倒序查找本次消息步长之后的步骤
            for line in reversed(lines):
                d = json.loads(line)
                step_idx = d.get("step_index", -1)
                step_type = d.get("type")
                step_status = d.get("status")

                if step_idx <= min_step_index:
                    continue

                last_observed_step = d

                if step_type == "PLANNER_RESPONSE":
                    # 关键判定：排除工具调用中间响应
                    tool_calls = d.get("tool_calls")
                    if tool_calls and len(tool_calls) > 0:
                        candidate_reply = None
                        break

                    content = d.get("content", "").strip()
                    if content and step_status in ["DONE", "ERROR"]:
                        if candidate_reply is None or candidate_reply.get("step_index") != step_idx:
                            candidate_reply = d
                            candidate_seen_time = time.time()
                        break
        except Exception:
            continue

        # 静默稳定期
        if candidate_reply:
            if time.time() - candidate_seen_time >= settle_seconds:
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

    return {
        "status": "timeout_unconfirmed",
        "waited_seconds": round(time.time() - t_start, 2),
        "last_observed_step_type": last_observed_step.get("type") if last_observed_step else None,
        "last_observed_step_index": last_observed_step.get("step_index") if last_observed_step else None,
        "note": "在规定时间内未观察到收敛的最终回复。系统已记录当前步态，严格未执行任何自动重发操作。"
    }


# ==============================================================================
# 6. 统一发送主接口 (Send Message)
# ==============================================================================
def send_desktop_message(
    recipient_id: str,
    prompt: str,
    as_user: bool = True,
    title: str | None = None,
    no_tracking_id: bool = False,
    expect_title: str | None = None,
    expect_workspace: str | None = None,
    verify: bool = True,
    verify_timeout: float = 15.0,
    wait_reply: bool = False,
    reply_timeout: float = 60.0,
    settle_seconds: float = 1.5
) -> dict[str, Any]:
    """
    向 AntiGravity 桌面版会话发送工作消息。
    参数说明:
      as_user: True 则以原生普通用户消息身份发送 (USER_EXPLICIT / USER_INPUT)，
               False 则以 daemon 系统消息身份发送 (SYSTEM_MESSAGE)
      no_tracking_id: True 则不附加 UUID 追踪标签 (纯净正文模式)
    """
    hub = discover_active_daemon_hub(mask_sensitive=False)
    if not hub:
        raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。请先打开桌面版。")

    # 1. 目标三维前置核对 (ID、标题、工作区)
    target_info = verify_target_session(recipient_id, expect_title, expect_workspace, hub)

    # 2. 生成客户端唯一追踪 ID (UUID)
    tracking_id = str(uuid.uuid4())
    tracking_tag = f"<!-- agy-msg-id: {tracking_id} -->" if not no_tracking_id else None

    # 3. 准备最终消息正文
    if tracking_tag:
        final_prompt = f"{prompt}\n{tracking_tag}"
    else:
        final_prompt = prompt

    # 4. 记录发送前基线 step_index
    baseline_step = get_current_max_step_index(recipient_id)

    # 5. 执行消息发送
    expected_step_type = "USER_INPUT" if as_user else "SYSTEM_MESSAGE"

    if as_user:
        # 【方式一 · 默认推荐】原生 Connect-RPC SendUserCascadeMessage (普通用户身份)
        rpc_payload = {
            "cascade_id": recipient_id,
            "message_text": final_prompt,
            "items": [{"text": final_prompt}],
            "client_message_id": tracking_id
        }
        call_connect_rpc("SendUserCascadeMessage", rpc_payload, hub=hub)
        identity_desc = {
            "channel": "Connect-RPC (SendUserCascadeMessage)",
            "message_identity": "USER_EXPLICIT / USER_INPUT (真实普通用户输入)",
            "system_disclaimer": False
        }
    else:
        # 【方式二 · 备用】agentapi send-message (系统级消息通道)
        msg_title = title or "Message from System"
        subargs = ["send-message", f"--title={msg_title}", recipient_id, final_prompt]
        code, data, raw_out = run_agentapi(subargs, hub)
        if code != 0 or data.get("error"):
            err_msg = data.get("error") or raw_out or f"Exit code {code}"
            raise RuntimeError(f"agentapi send-message 调用失败: {err_msg}")
        identity_desc = {
            "channel": "agentapi send-message",
            "message_identity": "SYSTEM / SYSTEM_MESSAGE (系统级通道)",
            "system_disclaimer": True
        }

    result_payload: dict[str, Any] = {
        "status": "sent",
        "target": target_info,
        "client_tracking_id": tracking_id if not no_tracking_id else None,
        "has_tracking_tag": tracking_tag is not None,
        "identity": identity_desc,
        "delivery": {
            "verified": False,
            "state": "unconfirmed",
            "transcript_step_index": None
        }
    }

    # 6. 送达核验 (严格限定从 baseline_step 之后检索)
    confirmed_step: int | None = None
    if verify:
        v_ok, v_step, v_data = verify_transcript_ingestion(
            recipient_id,
            tracking_tag=tracking_tag,
            raw_prompt=prompt,
            baseline_step=baseline_step,
            expected_type=expected_step_type,
            timeout=verify_timeout
        )
        if v_ok and v_step is not None:
            confirmed_step = v_step
            result_payload["delivery"] = {
                "verified": True,
                "state": "in_transcript",
                "transcript_step_index": confirmed_step,
                "verified_source": v_data.get("source"),
                "verified_type": v_data.get("type")
            }
        else:
            result_payload["delivery"] = {
                "verified": False,
                "state": "unconfirmed",
                "transcript_step_index": None,
                "note": f"在发送后的 {verify_timeout}s 内未能在会话轨迹中核对到入轨记录。"
            }

    # 7. 等待最终回复
    if wait_reply:
        if confirmed_step is not None:
            reply_outcome = wait_for_desktop_response(
                recipient_id,
                min_step_index=confirmed_step,
                hub=hub,
                timeout=reply_timeout,
                settle_seconds=settle_seconds
            )
        else:
            # 严格规则：未确认入轨则绝不猜测回复
            reply_outcome = {
                "status": "unconfirmed",
                "reason": "由于本次消息未被确认进入会话轨迹，按安全契约绝不回退步长猜测回复。",
                "content": None
            }
        result_payload["reply_outcome"] = reply_outcome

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
    """在 AntiGravity 桌面版中拉起新会话并执行初始 Prompt"""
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
常用场景示例:
  # 1. 探查运行中的守护进程与活跃会话
  python desktop_bridge.py discover

  # 2. 三维核对指定桌面会话元数据 (ID、标题、工作区)
  python desktop_bridge.py metadata "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" --expect-workspace="ForAgent"

  # 3. 以真实普通用户身份向指定已有会话发送消息 (默认附带 UUID 追踪标签与送达校验)
  python desktop_bridge.py send -s "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" -p "请分析当前模块的代码质量"

  # 4. 发送并同步等待最终答复 (自动排除中间工具调用，支持稳定期核验，超时不重发)
  python desktop_bridge.py send -s "b2261a4b-6bdb-429e-9114-ee8dd6d543e1" \\
      --expect-title="test" \\
      -p "请重构当前目录下的工具脚本" \\
      --wait --timeout=45

  # 5. 纯净模式发送 (不附加 UUID 追踪标签)
  python desktop_bridge.py send -s "<id>" -p "纯净提示词" --no-tracking-id

  # 6. 系统消息模式 (使用 agentapi send-message)
  python desktop_bridge.py send -s "<id>" -p "通知内容" --as-system --title="通知"

  # 7. 在桌面端拉起新会话
  python desktop_bridge.py new -p "帮我审查最新代码" --model=flash --title="代码审查"
        """
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. discover
    p_disc = subparsers.add_parser("discover", help="发现当前运行中的桌面版守护进程与活跃会话")
    p_disc.add_argument("--limit", type=int, default=8, help="展示的会话数量 (默认 8)")
    p_disc.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 2. metadata
    p_meta = subparsers.add_parser("metadata", help="获取指定桌面会话的元数据并支持防呆校验")
    p_meta.add_argument("session_id", help="桌面会话 UUID")
    p_meta.add_argument("--expect-title", help="校验标题是否包含指定文本")
    p_meta.add_argument("--expect-workspace", help="校验工作区路径是否包含指定目录")
    p_meta.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 3. send
    p_send = subparsers.add_parser("send", help="向指定桌面会话投递消息并校验送达与回复")
    p_send.add_argument("-s", "--session-id", required=True, help="目标桌面会话 ID")
    p_send.add_argument("-p", "--prompt", help="要注入的工作指示/提示词（支持直接传入文本，或传入 @filepath 从文件读取）")
    p_send.add_argument("--prompt-file", help="从指定的文本文件读取提示词（适用于长篇任务指令）")
    p_send.add_argument("--as-system", action="store_true", help="切换为系统消息通道 (默认是以普通用户身份发送)")
    p_send.add_argument("--title", help="消息标题 (仅在 --as-system 时生效)")
    p_send.add_argument("--no-tracking-id", action="store_true", help="不追加 UUID 追踪标签 (默认追加以防止同正文并发冲突)")
    p_send.add_argument("--expect-title", help="前置校验：目标会话标题必须包含该关键词，否则拒绝发送")
    p_send.add_argument("--expect-workspace", help="前置校验：目标会话绑定的工作区必须包含该路径，否则拒绝发送")
    p_send.add_argument("--no-verify", action="store_true", help="跳过轨迹入轨校验")
    p_send.add_argument("--verify-timeout", type=float, default=15.0, help="入轨核验超时秒数 (默认 15s)")
    p_send.add_argument("--wait", action="store_true", help="等待模型处理并提取最终收敛回复")
    p_send.add_argument("--timeout", type=float, default=60.0, help="等待最终回复的最大超时秒数 (默认 60s)")
    p_send.add_argument("--settle", type=float, default=1.5, help="最终回复静默稳定期秒数 (默认 1.5s)")
    p_send.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 4. new
    p_new = subparsers.add_parser("new", help="在 AntiGravity 桌面版拉起新会话")
    p_new.add_argument("-p", "--prompt", help="初始提示词（支持直接传入文本，或传入 @filepath 从文件读取）")
    p_new.add_argument("--prompt-file", help="从指定的文本文件读取初始提示词")
    p_new.add_argument("--title", help="会话标题")
    p_new.add_argument("--model", help="指定模型档位 (flash_lite / flash / pro) 或具体 model_id")
    p_new.add_argument("--profile", help="指定 profile")
    p_new.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 5. read-reply
    p_read = subparsers.add_parser("read-reply", help="读取指定会话的最新收敛回复")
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
                print(f"  - HTTP Port:    {hub.get('httpPort')} (Connect-RPC / gRPC)")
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
        prompt_content = args.prompt
        if args.prompt_file:
            try:
                with open(args.prompt_file, "r", encoding="utf-8") as f:
                    prompt_content = f.read()
            except Exception as e:
                print(f"[Error] 读取提示词文件失败: {e}", file=sys.stderr)
                sys.exit(1)
        elif prompt_content and prompt_content.startswith("@"):
            try:
                with open(prompt_content[1:], "r", encoding="utf-8") as f:
                    prompt_content = f.read()
            except Exception as e:
                print(f"[Error] 读取提示词文件失败: {e}", file=sys.stderr)
                sys.exit(1)

        if not prompt_content:
            print("[Error] 必须通过 -p 或 --prompt-file 提供提示词正文", file=sys.stderr)
            sys.exit(1)

        try:
            res = send_desktop_message(
                recipient_id=args.session_id,
                prompt=prompt_content,
                as_user=not args.as_system,
                title=args.title,
                no_tracking_id=args.no_tracking_id,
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
            identity = res.get("identity", {})
            delivery = res.get("delivery", {})

            print(f"目标会话: {target.get('session_id')} [{target.get('title') or '无标题'}]")
            print(f"工作区:   {target.get('workspaces')}")
            print(f"发送身份: {identity.get('message_identity')}")
            print(f"通信通道: {identity.get('channel')}")
            if res.get("client_tracking_id"):
                print(f"唯一追踪: {res.get('client_tracking_id')}")
            print(f"送达状态: {delivery.get('state')}")
            if delivery.get("transcript_step_index") is not None:
                print(f"轨迹步骤: Step {delivery.get('transcript_step_index')} [{delivery.get('verified_source') or 'USER_EXPLICIT'}]")

            if "reply_outcome" in res:
                outcome = res["reply_outcome"]
                print("---------------- 最终回复接收结果 ----------------")
                print(f"回复状态: {outcome.get('status')}")
                if outcome.get("status") == "replied":
                    print(f"答复步骤: Step {outcome.get('step_index')}")
                    print(f"消耗 Tokens: Input={outcome.get('input_tokens')}, Output={outcome.get('output_tokens')}")
                    print("\n[模型答复正文]:")
                    print(outcome.get("content"))
                elif outcome.get("status") == "timeout_unconfirmed":
                    print(f"[Warning] 等待回复超时 ({outcome.get('waited_seconds')}s)。")
                    print(f"提示: {outcome.get('note')}")
                elif outcome.get("status") == "unconfirmed":
                    print(f"[Warning] 未确认回复。原因: {outcome.get('reason')}")
            print("======================================================")

    # --------------------------------------------------------------------------
    # new 处理
    # --------------------------------------------------------------------------
    elif args.command == "new":
        prompt_content = args.prompt
        if args.prompt_file:
            try:
                with open(args.prompt_file, "r", encoding="utf-8") as f:
                    prompt_content = f.read()
            except Exception as e:
                print(f"[Error] 读取提示词文件失败: {e}", file=sys.stderr)
                sys.exit(1)
        elif prompt_content and prompt_content.startswith("@"):
            try:
                with open(prompt_content[1:], "r", encoding="utf-8") as f:
                    prompt_content = f.read()
            except Exception as e:
                print(f"[Error] 读取提示词文件失败: {e}", file=sys.stderr)
                sys.exit(1)

        if not prompt_content:
            print("[Error] 必须通过 -p 或 --prompt-file 提供提示词正文", file=sys.stderr)
            sys.exit(1)

        try:
            res = create_new_desktop_conversation(
                prompt=prompt_content,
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
        reply = wait_for_desktop_response(args.session_id, min_step_index=0, timeout=2.0)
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
