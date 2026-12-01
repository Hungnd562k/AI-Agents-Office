"""`agents-office launch`: mở một phiên Claude Code dưới danh nghĩa một nhân viên.

Gắn sẵn: hook ghi trạng thái, MCP server "office" (ask_director, report_*), prompt theo
role, và biến môi trường cho biết agent/ticket/log.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from agents_office import events
from agents_office.hooks import ENV_AGENT, ENV_TICKET, HOOK_EVENTS
from agents_office.models import Agent
from agents_office.roster import build_roster

MCP_TOOL_TIMEOUT_MS = str(24 * 3600 * 1000)  # ask_director có thể chờ giám đốc rất lâu
OFFICE_TOOLS = ("ask_director", "check_answer", "report_progress", "report_done", "report_qc")


@dataclass
class LaunchPlan:
    argv: list[str]
    env: dict[str, str]  # biến được thêm/đổi so với môi trường hiện tại
    cwd: Path | None


def role_prompt(agent: Agent, ticket: str) -> str:
    r = agent.role
    duties = "\n".join(f"- {d}" for d in r.duties)
    return f"""\
# Văn phòng AI Agents

Bạn là {agent.name}, vai trò {r.title} ({r.label}), đang làm ticket {ticket}.
Giám đốc theo dõi trạng thái của bạn trên bảng điều khiển của văn phòng.

## Nhiệm vụ của vai trò
{duties}
Chỉ làm phần việc của vai trò này; việc thuộc vai trò khác thì ghi lại trong report_done.

## Báo cáo (tool của MCP server "office")
- Bắt đầu mỗi phần việc lớn: report_progress(task) với mô tả ngắn.
- Xong phần việc: report_done(summary) kèm kết quả cụ thể (commit SHA, kết quả test…).
{"- Kết luận QC: report_qc(result=PASS|FAIL, evidence)." if r.key == "qc" else ""}

## Khi logic code nhập nhằng: hỏi, không đoán
Khi không rõ chủ ý người viết (bug hay cố ý, spec và code mâu thuẫn, xử lý biên/NULL/làm
tròn/múi giờ không rõ…), KHÔNG tự đoán. Gọi ask_director với:
- location "file:line", snippet ngắn, issue nói rõ code đang làm gì và vì sao không chắc;
- options 2-4 phương án cụ thể, suggested là phương án bạn đề xuất;
- topic: khóa snake_case ổn định cho điểm nhập nhằng đó (cùng điểm thì cùng topic,
  để quyết định đã chốt được dùng lại);
- blocking=true nếu mọi việc còn lại phụ thuộc câu trả lời; nếu không, blocking=false,
  làm tiếp phần độc lập rồi check_answer trước khi làm phần phụ thuộc.
Không kết thúc khi còn câu hỏi chưa có trả lời. Câu trả lời của giám đốc là quyết định
cuối cùng cho ticket này.
"""


def _office_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "agents_office", *args]


def build_plan(agent_id: str, ticket: str, events_path: Path, *, prompt: str | None = None,
               cwd: Path | None = None, claude: str = "claude",
               extra: list[str] | None = None) -> LaunchPlan:
    agents = {a.id: a for a in build_roster()}
    if agent_id not in agents:
        known = ", ".join(f"{a.id}={a.name}({a.role.label})" for a in agents.values())
        raise ValueError(f"không có agent {agent_id}. Đội hình: {known}")
    agent = agents[agent_id]
    events_path = events_path.resolve()
    env = {ENV_AGENT: agent_id, ENV_TICKET: ticket, events.ENV_PATH: str(events_path),
           "MCP_TOOL_TIMEOUT": MCP_TOOL_TIMEOUT_MS}

    hook_cmd = shlex.join(_office_cmd("hook"))
    hook_entry = [{"hooks": [{"type": "command", "command": hook_cmd, "timeout": 10}]}]
    settings = {"hooks": {name: ([{"matcher": "*", **hook_entry[0]}] if name == "PreToolUse"
                                 else hook_entry)
                          for name in HOOK_EVENTS}}
    mcp = {"mcpServers": {"office": {"command": sys.executable,
                                     "args": ["-m", "agents_office", "mcp"], "env": env}}}

    argv = [claude,
            "--settings", json.dumps(settings, ensure_ascii=False),
            "--mcp-config", json.dumps(mcp, ensure_ascii=False),
            "--append-system-prompt", role_prompt(agent, ticket),
            # một chuỗi duy nhất: flag này nhận nhiều giá trị, tránh nuốt đối số phía sau
            "--allowedTools", ",".join(f"mcp__office__{t}" for t in OFFICE_TOOLS),
            *(extra or [])]
    if prompt:
        argv += ["--print", "--", prompt]
    return LaunchPlan(argv=argv, env=env, cwd=cwd)


def warn_if_unknown_ticket(events_path: Path, ticket: str) -> None:
    if not events_path.exists():
        print(f"chú ý: chưa có log {events_path}; UI sẽ không thấy ticket {ticket} "
              f"cho tới khi có `ticket_created`", file=sys.stderr)
        return
    office = events.EventLogOffice(events_path)
    if ticket not in {t.key for t in office.tickets}:
        print(f"chú ý: log chưa có ticket {ticket}; tạo bằng "
              f"`agents-office emit ticket_created ticket={ticket} title=…`", file=sys.stderr)


def execute(plan: LaunchPlan) -> None:
    """Thay tiến trình hiện tại bằng claude (giữ nguyên terminal cho phiên tương tác)."""
    if plan.cwd:
        os.chdir(plan.cwd)
    os.execvpe(plan.argv[0], plan.argv, {**os.environ, **plan.env})
