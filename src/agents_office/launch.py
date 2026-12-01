"""`agents-office launch`: mở một phiên Claude Code dưới danh nghĩa một nhân viên.

Gắn sẵn: hook ghi trạng thái, MCP server "office" (ask_director, report_*), prompt theo
role, và biến môi trường cho biết agent/ticket/log.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from agents_office import events
from agents_office.hooks import ENV_AGENT, ENV_SESSION_TICKET, ENV_STAGE, ENV_TICKET, HOOK_EVENTS
from agents_office.models import Agent
from agents_office.roster import ENV_ROSTER, Roster, resolve_roster

MCP_TOOL_TIMEOUT_MS = str(24 * 3600 * 1000)  # ask_director có thể chờ giám đốc rất lâu
STREAM_JSON_ARGS = ("--output-format", "stream-json", "--verbose")
OFFICE_TOOLS = ("ask_director", "check_answer", "report_progress", "report_done", "report_qc")


@dataclass
class SessionTicket:
    """Ticket tự tạo cho phiên không gắn ticket; tự đóng khi phiên kết thúc."""

    key: str
    title: str
    scope: list[str]
    stage: str


@dataclass
class LaunchPlan:
    argv: list[str]
    env: dict[str, str]  # biến được thêm/đổi so với môi trường hiện tại
    cwd: Path | None
    ticket: str
    session: SessionTicket | None = None
    agent: str = ""
    # token của office: chỉ đưa vào môi trường tiến trình claude, không vào argv/MCP config/dry-run
    secret_env: dict[str, str] = field(default_factory=dict)
    office_doc: Path | None = None  # .office/OFFICE.md được đặt trước prompt theo role


def role_prompt(agent: Agent, ticket: str, session: bool = False) -> str:
    r = agent.role
    duties = "\n".join(f"- {d}" for d in r.duties)
    work = (f"đang trong một phiên làm việc tự do (mã {ticket}), không gắn ticket cụ thể; "
            f"yêu cầu đến từ người dùng trong phiên" if session
            else f"đang làm ticket {ticket}")
    return f"""\
# Văn phòng AI Agents

Bạn là {agent.name}, vai trò {r.title} ({r.label}), {work}.
Giám đốc theo dõi trạng thái của bạn trên bảng điều khiển của văn phòng.

## Nhiệm vụ của vai trò
{duties}
Chỉ làm phần việc của vai trò này; việc thuộc vai trò khác thì ghi lại trong report_done.

## Báo cáo (tool của MCP server "office")
- Bắt đầu mỗi phần việc lớn: report_progress(task) với mô tả ngắn.
- Xong phần việc: report_done(summary) kèm kết quả cụ thể (commit SHA, kết quả test…).
{QC_LINE if r.key in QC_ROLES else ""}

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


QC_ROLES = ("qc", "tester", "reviewer")
QC_LINE = ("- Kết luận: report_qc(result=PASS|FAIL, evidence). FAIL đưa ticket về bước code, "
           "evidence là thứ DEV đọc để sửa.")


def ticket_brief(events_path: Path, ticket: str, roster: Roster | None = None) -> str | None:
    """Nội dung ticket cho agent: yêu cầu, quyết định đã chốt, bàn giao của các bước trước.

    None nếu log chưa có ticket này."""
    if not events_path.exists():
        return None
    office = events.EventLogOffice(events_path, roster=roster)
    try:
        t = office.ticket(ticket)
    except KeyError:
        return None
    stages = {s.key: s.label for s in office.roster.stages}
    names = {a.id: f"{a.name} ({a.role.label})" for a in office.agents}
    out = [f"# Ticket {t.key}: {t.title}", "",
           f"Phạm vi: {', '.join(t.scope)}. Bước hiện tại: {office.roster.stages[t.stage].label}."]
    if t.description:
        out += ["", "## Yêu cầu của giám đốc", t.description.strip()]
    if t.decisions():
        out += ["", "## Quyết định giám đốc đã chốt (làm theo, không hỏi lại)"]
        out += [f"- [{q.tpl.topic}] {q.tpl.issue} → **{q.answer}**" for q in t.decisions()]
    if t.handoffs:
        out += ["", "## Bàn giao từ các bước trước (cũ → mới)"]
        for h in t.handoffs:
            flag = " ⚠ CẦN SỬA" if h.kind == "qc_fail" else ""
            out.append(f"- {stages.get(h.stage, h.stage)} · {names.get(h.agent_id, h.agent_id)}"
                       f"{flag}: {h.summary}")
        if t.handoffs[-1].kind == "qc_fail":
            out += ["", "Lần bàn giao cuối là FAIL: sửa đúng các lỗi nêu trong evidence đó."]
    return "\n".join(out)


def _office_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "agents_office", *args]


def describe_roster(roster: Roster) -> str:
    return ", ".join(f"{a.id}={a.name}({a.role.label})" for a in roster.build_agents())


def build_plan(agent_id: str, ticket: str | None, events_path: Path, *,
               roster: Roster | None = None, prompt: str | None = None,
               cwd: Path | None = None, claude: str = "claude",
               extra: list[str] | None = None, stage: str | None = None,
               allowed_tools: list[str] | None = None,
               permission_mode: str | None = None,
               stream_json: bool | None = None) -> LaunchPlan:
    """Không có `ticket` thì tạo ticket theo phiên (S-<agent>-xxxx), đóng khi phiên kết thúc.

    `stream_json` (mặc định: bật khi có `prompt`): phiên `--print` xuất
    `--output-format stream-json --verbose` để `run-agent` bắt sự kiện rate-limit và ghi usage
    (phiên --print không chạy statusLine). `launch -p` trên terminal tắt cờ này."""
    roster = roster or resolve_roster()
    agents = {a.id: a for a in roster.build_agents()}
    if agent_id not in agents:
        raise ValueError(f"không có agent {agent_id}. Đội hình {roster.name}: "
                         f"{describe_roster(roster)}")
    agent = agents[agent_id]
    session = None
    if not ticket:
        ticket = f"S-{agent_id}-{uuid.uuid4().hex[:4]}"
        title = " ".join(prompt.split())[:60] if prompt else f"Phiên của {agent.name}"
        session = SessionTicket(key=ticket, title=title, scope=[agent.role.key],
                                stage=roster.stages[roster.stage_for_role(agent.role.key)].key)
    events_path = events_path.resolve()
    env = {ENV_AGENT: agent_id, ENV_TICKET: ticket, events.ENV_PATH: str(events_path),
           "MCP_TOOL_TIMEOUT": MCP_TOOL_TIMEOUT_MS}
    if session:
        env[ENV_SESSION_TICKET] = "1"
    if stage:
        env[ENV_STAGE] = stage
    if roster.source:
        env[ENV_ROSTER] = str(roster.source)

    # Prompt chung của office đứng trước, giống hệt nhau cho mọi agent → dùng chung prompt cache.
    from agents_office.office_setup import PROMPT_NAME, launch_env
    office_dir = events_path.parent
    doc = office_dir / PROMPT_NAME
    system_prompt = role_prompt(agent, ticket, session=session is not None)
    if doc.is_file():
        system_prompt = doc.read_text(encoding="utf-8").rstrip() + "\n\n" + system_prompt
    brief = None if session else ticket_brief(events_path, ticket, roster)
    if brief:  # đặt cuối cùng: phần đổi theo ticket không làm hỏng tiền tố cache
        system_prompt += "\n" + brief + "\n"
    secret_env = launch_env(office_dir)
    env.update({k: v for k, v in secret_env.items() if not k.endswith("_TOKEN")
                and k not in ("GITLAB_TOKEN", "GH_TOKEN", "JIRA_API_TOKEN")})
    secret_env = {k: v for k, v in secret_env.items() if k not in env}

    hook_cmd = shlex.join(_office_cmd("hook"))
    hook_entry = [{"hooks": [{"type": "command", "command": hook_cmd, "timeout": 10}]}]
    settings = {"hooks": {name: ([{"matcher": "*", **hook_entry[0]}] if name == "PreToolUse"
                                 else hook_entry)
                          for name in HOOK_EVENTS},
                # ghi usage 5h/tuần cho panel (chỉ chạy ở phiên interactive;
                # phiên --print lấy usage qua stream-json, xem dispatch.run_agent)
                "statusLine": {"type": "command",
                               "command": shlex.join(_office_cmd("statusline"))}}
    mcp = {"mcpServers": {"office": {"command": sys.executable,
                                     "args": ["-m", "agents_office", "mcp"], "env": env}}}

    argv = [claude,
            "--settings", json.dumps(settings, ensure_ascii=False),
            "--mcp-config", json.dumps(mcp, ensure_ascii=False),
            "--append-system-prompt", system_prompt,
            # một chuỗi duy nhất: flag này nhận nhiều giá trị, tránh nuốt đối số phía sau
            "--allowedTools", ",".join([*(f"mcp__office__{t}" for t in OFFICE_TOOLS),
                                        *(allowed_tools or [])]),
            *(["--permission-mode", permission_mode] if permission_mode else []),
            *(extra or [])]
    if prompt:
        if stream_json is not False:
            argv += [*STREAM_JSON_ARGS]
        argv += ["--print", "--", prompt]
    return LaunchPlan(argv=argv, env=env, cwd=cwd, ticket=ticket, session=session,
                      agent=agent_id, secret_env=secret_env,
                      office_doc=doc if doc.is_file() else None)


def open_session_ticket(plan: LaunchPlan, events_path: Path) -> None:
    """Ghi ticket theo phiên lên bảng và giao cho agent."""
    s = plan.session
    if s is None:
        return
    events.append_event(events_path, "ticket_created", by="launch", ticket=s.key,
                        title=s.title, scope=s.scope, session=True)
    events.append_event(events_path, "stage_started", by="launch", ticket=s.key,
                        stage=s.stage, assignees=[plan.agent])


def warn_if_unknown_ticket(events_path: Path, ticket: str, roster: Roster | None = None) -> None:
    if not events_path.exists():
        print(f"chú ý: chưa có log {events_path}; UI sẽ không thấy ticket {ticket} "
              f"cho tới khi có `ticket_created`", file=sys.stderr)
        return
    office = events.EventLogOffice(events_path, roster=roster)
    if ticket not in {t.key for t in office.tickets}:
        print(f"chú ý: log chưa có ticket {ticket}; tạo bằng "
              f"`agents-office emit ticket_created ticket={ticket} title=…`", file=sys.stderr)


def execute(plan: LaunchPlan) -> None:
    """Thay tiến trình hiện tại bằng claude (giữ nguyên terminal cho phiên tương tác)."""
    if plan.cwd:
        os.chdir(plan.cwd)
    os.execvpe(plan.argv[0], plan.argv, {**os.environ, **plan.env, **plan.secret_env})
