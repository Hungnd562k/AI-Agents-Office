"""Hook Claude Code → event `agent_status`.

Claude Code gọi `agents-office hook` với JSON của hook trên stdin. Agent/ticket lấy từ
biến môi trường (do `agents-office launch` đặt). Không có `AGENTS_OFFICE_AGENT` thì không
làm gì, nên cài hook toàn cục cũng vô hại. Hook không bao giờ làm hỏng phiên Claude:
mọi lỗi đều nuốt, luôn thoát mã 0.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from agents_office import events

ENV_AGENT = "AGENTS_OFFICE_AGENT"
ENV_TICKET = "AGENTS_OFFICE_TICKET"
ENV_STAGE = "AGENTS_OFFICE_STAGE"  # stage do bộ điều phối giao (ghi kèm handoff)
ENV_SESSION_TICKET = "AGENTS_OFFICE_SESSION_TICKET"  # "1": ticket theo phiên, đóng khi hết phiên
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "Notification", "Stop",
               "SessionEnd")
MCP_PREFIX = "mcp__office__"  # tool của chính văn phòng tự ghi event, hook bỏ qua
TASK_MAX = 60


def _short(text: Any, limit: int = TASK_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool(name: str, inp: dict[str, Any]) -> str:
    """Mô tả ngắn một lần gọi tool, hiện ở dòng 'Việc' trên bàn nhân viên."""
    inp = inp or {}
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
    if name == "Bash":
        return _short(f"$ {inp.get('description') or inp.get('command', '')}")
    if name in ("Read", "Edit", "Write", "NotebookEdit") and path:
        verb = {"Read": "Đọc", "Edit": "Sửa", "Write": "Ghi", "NotebookEdit": "Sửa"}[name]
        return _short(f"{verb} {Path(path).name}")
    if name in ("Grep", "Glob"):
        return _short(f"Tìm {inp.get('pattern', '')}")
    if name in ("WebFetch", "WebSearch"):
        return _short(f"Tra web {inp.get('url') or inp.get('query') or ''}")
    if name in ("Agent", "Task"):
        return _short(f"Giao subagent: {inp.get('description', '')}")
    if name.startswith("mcp__"):
        _, server, tool = (name.split("__", 2) + ["", ""])[:3]
        return _short(f"{server}: {tool}")
    return _short(name)


def status_for(hook: dict[str, Any]) -> tuple[str, str] | None:
    """(status, task) cho một hook, hoặc None nếu không cần ghi gì."""
    kind = hook.get("hook_event_name")
    if kind == "SessionStart":
        return "working", "Bắt đầu phiên"
    if kind == "UserPromptSubmit":
        return "working", _short(f"Nhận yêu cầu: {hook.get('prompt', '')}")
    if kind == "PreToolUse":
        name = str(hook.get("tool_name", ""))
        if name.startswith(MCP_PREFIX):
            return None
        return "working", describe_tool(name, hook.get("tool_input") or {})
    if kind == "Notification":
        return "waiting", _short(hook.get("message") or "Chờ người dùng")
    if kind == "Stop":
        return "waiting", "Xong lượt, chờ lệnh"
    if kind == "SessionEnd":
        return "idle", ""
    return None


def run(stdin: TextIO = sys.stdin, env: dict[str, str] | None = None) -> int:
    env = dict(os.environ) if env is None else env
    agent = env.get(ENV_AGENT)
    if not agent:
        return 0
    try:
        hook = json.load(stdin)
        result = status_for(hook)
        if result is None:
            return 0
        status, task = result
        fields: dict[str, Any] = {"agent": agent, "status": status}
        if status != "idle":
            fields["task"] = task
            if env.get(ENV_TICKET):
                fields["ticket"] = env[ENV_TICKET]
        path = Path(env.get(events.ENV_PATH) or events.DEFAULT_PATH)
        if hook.get("hook_event_name") in ("SessionStart", "SessionEnd") and hook.get("session_id"):
            link = {k: v for k, v in (("ticket", env.get(ENV_TICKET)), ("stage", env.get(ENV_STAGE)),
                                      ("transcript", hook.get("transcript_path")),
                                      ("cwd", hook.get("cwd"))) if v}
            events.append_event(path, "session", by=f"hook:{hook['hook_event_name']}", agent=agent,
                                session=str(hook["session_id"]),
                                phase="start" if hook["hook_event_name"] == "SessionStart" else "end",
                                **link)
        if (hook.get("hook_event_name") == "SessionEnd" and env.get(ENV_SESSION_TICKET) == "1"
                and env.get(ENV_TICKET)):
            events.append_event(path, "ticket_done", by="hook:SessionEnd",
                                ticket=env[ENV_TICKET], reason="phiên kết thúc")
        events.append_event(path, "agent_status", by=f"hook:{hook.get('hook_event_name')}",
                            **fields)
    except Exception as e:  # noqa: BLE001 — hook không được làm hỏng phiên Claude
        print(f"agents-office hook: {e}", file=sys.stderr)
    return 0
