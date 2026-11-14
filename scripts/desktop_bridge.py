#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度技能)
基于 AntiGravity Desktop (Electron) 官方内置的 agentapi 接口与 Daemon Hub 通道，
实现面向桌面版会话的无头 RPC 级消息投递、元数据检索、新会话开辟与真送达校验。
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
    """获取 AntiGravity 桌面版主数据目录"""
    return Path.home() / ".gemini" / "antigravity"


def find_agentapi_binary() -> str:
    """智能查找可执行 agentapi 的二进制程序（优先 language_server.exe，备选 agy.exe）"""
    # 1. 优先使用桌面版安装目录内置的 language_server.exe
    ls_path = Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "bin" / "language_server.exe"
    if ls_path.exists():
        return str(ls_path)

    # 2. 备选：查找环境变量 PATH 中的 agy 或标准安装路径
    agy_which = shutil.which("agy") or shutil.which("agy.exe")
    if agy_which:
        return agy_which

    local_agy = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if local_agy.exists():
        return str(local_agy)

    raise FileNotFoundError("未找到 language_server.exe 或 agy.exe，无法调用 agentapi。")


def discover_active_daemon_hub() -> dict[str, Any] | None:
    """
    扫描 ~/.gemini/antigravity/daemon/hub_*.json
    严格按 PID 存活状态过滤历史死进程残留文件，返回当前活跃的 Language Server 连接配置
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
                    data["hub_file"] = str(hf)
                    return data
        except Exception:
            continue

    return None


def run_agentapi(subargs: list[str], hub: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], str]:
    """
    配置必需的环境变量并执行 agentapi 子命令
    返回: (exit_code, parsed_json_response, raw_stdout)
    """
    if hub is None:
        hub = discover_active_daemon_hub()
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
# 2. 会话元数据与桌面活跃会话探查
# ==============================================================================
def get_conversation_metadata(conversation_id: str, hub: dict[str, Any] | None = None) -> dict[str, Any]:
    """获取指定桌面会话的元数据，若不存在或服务报错则抛出异常"""
    code, data, raw = run_agentapi(["get-conversation-metadata", conversation_id], hub)
    if code != 0 or data.get("error"):
        err_msg = data.get("error") or raw or f"Exit code {code}"
        raise RuntimeError(f"获取会话元数据失败 (ID: {conversation_id}): {err_msg}")
    
    meta = data.get("response", {}).get("conversationMetadata", {}).get("metadata", {})
    return meta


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

    # 按数据库更新时间倒序扫描
    if conv_db_dir.exists():
        dbs = sorted(conv_db_dir.glob("*.db"), key=lambda f: f.stat().st_mtime, reverse=True)
        for db_file in dbs[:limit * 2]:
            sid = db_file.stem
            is_active = sid in active_ids

            meta_info: dict[str, Any] = {
                "session_id": sid,
                "is_active": is_active,
                "last_modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(db_file.stat().st_mtime)),
                "title": None,
                "workspace": None
            }

            # 尝试从 annotations 读取标题
            ann_file = base_dir / "annotations" / f"{sid}.pbtxt"
            if ann_file.exists():
                try:
                    with open(ann_file, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                        m_title = re.search(r'title:\s*"(.*?)"', content)
                        if m_title:
                            meta_info["title"] = m_title.group(1)
                except Exception:
                    pass

            results.append(meta_info)
            if len(results) >= limit:
                break

    return results


# ==============================================================================
# 3. 消息投递与真实送达校验 (Delivery Verification)
# ==============================================================================
def get_messages_snapshot(session_id: str) -> dict[str, Any]:
    """读取目标会话 messages/ 目录快照（用于投递前后比对）"""
    msg_dir = get_desktop_dir() / "brain" / session_id / ".system_generated" / "messages"
    undelivered_dir = msg_dir / "undelivered"
    read_file = msg_dir / "read.json"

    delivered_files: set[str] = set()
    undelivered_files: set[str] = set()
    read_map: dict[str, bool] = {}

    if msg_dir.exists():
        for f in msg_dir.glob("*.json"):
            if f.name != "read.json":
                delivered_files.add(f.stem)

    if undelivered_dir.exists():
        for f in undelivered_dir.iterdir():
            undelivered_files.add(f.name)

    if read_file.exists():
        try:
            with open(read_file, "r", encoding="utf-8") as f:
                read_map = json.load(f)
        except Exception:
            pass

    return {
        "delivered": delivered_files,
        "undelivered": undelivered_files,
        "read": read_map
    }


def send_desktop_message(
    recipient_id: str,
    content: str,
    title: str | None = None,
    verify: bool = True,
    verify_timeout: float = 15.0
) -> dict[str, Any]:
    """
    向指定的桌面版会话发送消息（带前置存在性核验与落盘送达校验）
    """
    hub = discover_active_daemon_hub()
    if not hub:
        raise RuntimeError("未检测到运行中的 AntiGravity 桌面版 Language Server 进程。请先打开 AntiGravity 桌面版。")

    # 1. 前置校验：调用 get-conversation-metadata 确保目标会话确实存在
    try:
        meta = get_conversation_metadata(recipient_id, hub)
    except Exception as e:
        raise RuntimeError(f"目标会话前置存在性校验失败，中止消息发送（避免生成孤立投递记录）: {e}")

    # 2. 投递前快照
    baseline = get_messages_snapshot(recipient_id)

    # 3. 构造 agentapi send-message 参数
    subargs = ["send-message"]
    if title:
        subargs.append(f"--title={title}")
    subargs.extend([recipient_id, content])

    # 4. 执行发送
    code, data, raw = run_agentapi(subargs, hub)
    if code != 0 or data.get("error"):
        err_msg = data.get("error") or raw or f"Exit code {code}"
        raise RuntimeError(f"调用 agentapi send-message 失败: {err_msg}")

    result_payload: dict[str, Any] = {
        "status": "sent",
        "recipient_id": recipient_id,
        "title": title or "Message from System",
        "verified": False,
        "message_id": None,
        "delivery_state": "in_queue"
    }

    if not verify:
        return result_payload

    # 5. 送达校验 (方案 C · Desktop 版专属)：
    # 轮询检查 messages/ 目录是否产生了新消息文件，并观察其在 undelivered 与 read.json 的流转状态
    start_time = time.time()
    detected_msg_id = None

    while time.time() - start_time < verify_timeout:
        time.sleep(0.3)
        current = get_messages_snapshot(recipient_id)

        # 发现新增的 message 文件
        new_delivered = current["delivered"] - baseline["delivered"]
        new_undelivered = current["undelivered"] - baseline["undelivered"]

        if new_delivered:
            detected_msg_id = next(iter(new_delivered))
            result_payload["message_id"] = detected_msg_id
            result_payload["verified"] = True

            # 检查是否已读
            if current["read"].get(detected_msg_id):
                result_payload["delivery_state"] = "consumed_and_read"
                return result_payload
            else:
                result_payload["delivery_state"] = "delivered_to_session"
                return result_payload

        if new_undelivered:
            detected_msg_id = next(iter(new_undelivered))
            result_payload["message_id"] = detected_msg_id
            result_payload["verified"] = True
            result_payload["delivery_state"] = "queued_undelivered"
            # 持续等待目标会话消费
            continue

    if detected_msg_id:
        result_payload["verified"] = True
        return result_payload

    raise RuntimeError(
        f"【送达校验超时】消息已发送，但在 {verify_timeout}s 内未在会话 messages/ 目录检测到新增落盘文件！"
    )


def wait_for_desktop_response(
    session_id: str,
    timeout: float = 60.0,
    since_timestamp: float | None = None
) -> dict[str, Any] | None:
    """监听桌面版会话 transcript.jsonl，等待助手产生新的 PLANNER_RESPONSE"""
    transcript_path = get_desktop_dir() / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    start_time = time.time()
    t_ref = since_timestamp or start_time

    # 记录已知的最大 step_index
    baseline_step = -1
    if transcript_path.exists():
        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.strip():
                        d = json.loads(line)
                        baseline_step = max(baseline_step, d.get("step_index", -1))
        except Exception:
            pass

    while time.time() - start_time < timeout:
        time.sleep(1.0)
        if not transcript_path.exists():
            continue

        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [l.strip() for l in f if l.strip()]

            for line in reversed(lines):
                d = json.loads(line)
                step_idx = d.get("step_index", -1)
                step_type = d.get("type")
                step_status = d.get("status")

                if step_idx > baseline_step and step_type == "PLANNER_RESPONSE":
                    if step_status in ["DONE", "ERROR"]:
                        return d
        except Exception:
            continue

    return None


# ==============================================================================
# 4. 桌面端新建会话 (new-conversation)
# ==============================================================================
def create_new_desktop_conversation(
    prompt: str,
    title: str | None = None,
    model: str | None = None,
    profile: str | None = None
) -> dict[str, Any]:
    """在 AntiGravity 桌面版中新建会话并执行初始 Prompt"""
    hub = discover_active_daemon_hub()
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
# 5. CLI 命令行入口与交互编排
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="AntiGravity Desktop Bridge (桌面版会话写入与跨智能体调度工具)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 1. 发现当前运行中的桌面版 Language Server 与活跃会话
  python desktop_bridge.py discover

  # 2. 查询指定桌面会话的元数据
  python desktop_bridge.py metadata "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6"

  # 3. 向桌面版会话发送提示词并校验送达
  python desktop_bridge.py send -s "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6" -p "请分析当前模块架构"

  # 4. 发送并阻塞等待桌面端模型完成回复
  python desktop_bridge.py send -s "3ebb4c0f-3f08-4166-ba9a-c0f49a948fa6" -p "重构此函数" --wait

  # 5. 在桌面版拉起新会话并指派任务
  python desktop_bridge.py new -p "帮我审查最新策略代码" --model=flash --title="代码审查任务"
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
    p_meta.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 3. send
    p_send = subparsers.add_parser("send", help="向指定桌面会话投递消息并校验送达")
    p_send.add_argument("-s", "--session-id", required=True, help="目标桌面会话 ID")
    p_send.add_argument("-p", "--prompt", required=True, help="要注入的提示词/消息内容")
    p_send.add_argument("--title", help="消息标题 (默认: Message from System)")
    p_send.add_argument("--no-verify", action="store_true", help="跳过 messages 目录落盘校验")
    p_send.add_argument("--verify-timeout", type=float, default=15.0, help="送达校验超时秒数 (默认 15s)")
    p_send.add_argument("--wait", action="store_true", help="等待模型处理并提取最新回复")
    p_send.add_argument("--timeout", type=float, default=60.0, help="等待回复的最大超时秒数 (默认 60s)")
    p_send.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 4. new
    p_new = subparsers.add_parser("new", help="在 AntiGravity 桌面版拉起新会话")
    p_new.add_argument("-p", "--prompt", required=True, help="初始提示词")
    p_new.add_argument("--title", help="会话标题")
    p_new.add_argument("--model", help="指定模型档位 (flash_lite / flash / pro) 或具体 model_id")
    p_new.add_argument("--profile", help="指定 profile")
    p_new.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")

    # 5. read-reply
    p_read = subparsers.add_parser("read-reply", help="读取指定会话的最新回复")
    p_read.add_argument("-s", "--session-id", required=True, help="目标会话 ID")
    p_read.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    args = parser.parse_args()

    # --------------------------------------------------------------------------
    # discover 处理
    # --------------------------------------------------------------------------
    if args.command == "discover":
        hub = discover_active_daemon_hub()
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
                print(f"  - CSRF Token:   {hub.get('csrfToken')[:8]}...{hub.get('csrfToken')[-4:]}")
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
            meta = get_conversation_metadata(args.session_id)
            if args.json:
                print(json.dumps(meta, ensure_ascii=False, indent=2))
            else:
                print(f"================ 会话元数据 (ID: {args.session_id}) ================")
                print(f"根会话 ID:   {meta.get('rootConversationId')}")
                print(f"创建时间:     {meta.get('createdAt')}")
                print(f"项目 ID:     {meta.get('projectId')}")
                workspaces = meta.get("workspaces", [])
                if workspaces:
                    print("绑定工作区:")
                    for w in workspaces:
                        print(f"  - {w.get('workspaceFolderAbsoluteUri')}")
                print("====================================================================")
        except Exception as e:
            print(f"[Error] {e}", file=sys.stderr)
            sys.exit(1)

    # --------------------------------------------------------------------------
    # send 处理
    # --------------------------------------------------------------------------
    elif args.command == "send":
        t_send_start = time.time()
        try:
            res = send_desktop_message(
                recipient_id=args.session_id,
                content=args.prompt,
                title=args.title,
                verify=not args.no_verify,
                verify_timeout=args.verify_timeout
            )
        except Exception as e:
            print(f"[Error] 消息投递失败: {e}", file=sys.stderr)
            sys.exit(1)

        # 等待回复
        if args.wait:
            if not args.json:
                print(f"[Wait] 消息已送达 (MsgID={res.get('message_id')})，正在等待模型响应 (最大超时 {args.timeout}s)...")
            reply = wait_for_desktop_response(args.session_id, timeout=args.timeout, since_timestamp=t_send_start)
            if reply:
                res["reply"] = reply.get("content", "")
                res["reply_step"] = reply
                if not args.json:
                    print("\n[AntiGravity 桌面版回复]:")
                    print(reply.get("content", ""))
            else:
                res["reply"] = None
                res["wait_status"] = "timeout"
                if not args.json:
                    print(f"[Warning] 等待回复超时 ({args.timeout}s)，但消息已确认投递入队列。")

        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not args.wait:
                print(f"[Success] 消息已成功注入 AntiGravity 桌面版会话！")
                print(f"  - 目标会话: {res['recipient_id']}")
                print(f"  - 消息 ID:   {res['message_id']}")
                print(f"  - 队列状态: {res['delivery_state']}")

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
        transcript_path = get_desktop_dir() / "brain" / args.session_id / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript_path.exists():
            print(f"[Error] 会话轨迹日志不存在: {transcript_path}", file=sys.stderr)
            sys.exit(1)

        with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [l.strip() for l in f if l.strip()]

        last_reply = None
        for line in reversed(lines):
            try:
                data = json.loads(line)
                if data.get("type") == "PLANNER_RESPONSE":
                    last_reply = data
                    break
            except Exception:
                continue

        if not last_reply:
            print("[Warning] 未找到助手的回复记录。")
            return

        if args.json:
            print(json.dumps(last_reply, ensure_ascii=False, indent=2))
        else:
            print(f"[会话 ID]: {args.session_id}")
            print(f"[时间]:   {last_reply.get('created_at')}")
            print("-" * 60)
            print(last_reply.get("content", ""))


if __name__ == "__main__":
    main()
