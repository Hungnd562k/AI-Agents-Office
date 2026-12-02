"""`agents-office launch`: mở một phiên Claude Code dưới danh nghĩa một nhân viên.

Gắn sẵn: hook ghi trạng thái, MCP server "office" (ask_director, report_*), prompt theo
role, và biến môi trường cho biết agent/ticket/log.
"""

from __future__ import annotations

import json
import os
import re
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
ENV_CACHE_TTL = "CLAUDE_CODE_PROMPT_CACHE_TTL"  # "5m" | "1h"
TMP_DIR = ".agent-tmp"  # file tạm của agent trong thư mục làm việc (git bỏ qua)
MCP_SERVERS_FILE = "mcp-servers.json"  # MCP ngoài của office cho phiên gọn (0600, có thể chứa token)
# Built-in luôn có ở phiên gọn: ToolSearch để nạp tool MCP bị hoãn (deferred).
LEAN_BASE_TOOLS = ("ToolSearch",)


@dataclass
class Lean:
    """Thu gọn phiên agent chạy nền để đỡ tốn usage.

    Mỗi lượt gửi lại toàn bộ context, nên phần khởi đầu của phiên (system prompt, mô tả tool,
    MCP server, skill, plugin) nhân lên theo số lượt. Phiên gọn chỉ nạp những gì office cần:
    - `--strict-mcp-config`: chỉ MCP "office" + các server có trong allowed_tools
      (không nạp connector claude.ai, server khác của người dùng);
    - `--tools`: chỉ built-in tool có trong allowed_tools (+ ToolSearch);
    - `--setting-sources`: bỏ settings người dùng (plugin, hook, statusLine toàn cục…);
    - `--model` theo stage/role, `--disallowedTools` (mặc định cấm chạy `claude` lồng);
    - `cache_ttl`: TTL prompt cache (CLAUDE_CODE_PROMPT_CACHE_TTL). Mặc định của Claude Code trên
      gói subscription là 1h, ghi cache giá cao hơn; agent chạy nền gọi API liên tục nên 5m đủ."""

    model: str = ""
    effort: str = ""
    strict_mcp: bool = True
    skills: bool = True
    setting_sources: str = "project,local"
    disallowed_tools: tuple[str, ...] = ("Bash(claude:*)", "Bash(claude)")
    cache_ttl: str = "5m"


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


def agent_prompt(agent: Agent, ticket: str, session: bool = False) -> str:
    """Phần riêng của agent: tên, vai trò, nhiệm vụ, ticket."""
    r = agent.role
    duties = "\n".join(f"- {d}" for d in r.duties)
    work = (f"đang trong một phiên làm việc tự do (mã {ticket}), không gắn ticket cụ thể; "
            f"yêu cầu đến từ người dùng trong phiên" if session
            else f"đang làm ticket {ticket}")
    qc = f"\n{QC_LINE}" if r.key in QC_ROLES else ""
    return f"""\
# Vai trò của bạn

Bạn là {agent.name}, vai trò {r.title} ({r.label}), {work}.

## Nhiệm vụ của vai trò
{duties}
Chỉ làm phần việc của vai trò này; việc thuộc vai trò khác thì ghi lại trong report_done.{qc}
"""


def common_prompt() -> str:
    """Quy tắc chung của mọi agent (giống hệt nhau giữa các phiên → nằm trong prompt cache)."""
    return f"""\
# Văn phòng AI Agents

Giám đốc theo dõi trạng thái của bạn trên bảng điều khiển của văn phòng.

## Báo cáo (tool của MCP server "office")
- Bắt đầu mỗi phần việc lớn: report_progress(task) với mô tả ngắn.
- Xong phần việc: report_done(summary) kèm kết quả cụ thể (commit SHA, kết quả test…).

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
cuối cùng cho ticket này. Chờ trả lời: check_answer(wait_seconds=240) (dưới 5 phút, prompt
cache còn hiệu lực), không gọi lặp ngắn hơn.

## Tiết kiệm token (mỗi lượt gửi lại toàn bộ hội thoại)
- Gộp nhiều lệnh đọc vào một lượt; đọc đúng đoạn cần (Read offset/limit, Grep), `git diff
  --stat` trước rồi mới diff từng file; lọc output bằng `| head`/`| tail`.
- Lệnh bị từ chối quyền: không thử lại lệnh đó hay biến thể của nó; đổi cách khác hoặc ghi
  vào report_done.
- Không chạy `claude` lồng bên trong, không mở subagent; chạy test bằng lệnh test của dự án,
  chỉ in phần tóm tắt/lỗi.
"""


def role_prompt(agent: Agent, ticket: str, session: bool = False) -> str:
    return agent_prompt(agent, ticket, session) + "\n" + common_prompt()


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


def bash_heads(allowed: list[str]) -> list[str]:
    """Lệnh Bash được phép theo allowed_tools ("Bash(git:*)" → "git", "Bash(npm run:*)" → "npm run")."""
    out = []
    for t in allowed:
        m = re.fullmatch(r"Bash\((.+?)(?::\*)?\)", t.strip())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def bash_rules(allowed: list[str]) -> str:
    """Quy tắc gọi Bash để không bị chặn quyền (phiên chạy nền không ai duyệt hộ).

    Giống nhau cho mọi agent của office → đặt ngay sau OFFICE.md, trước phần theo agent/ticket,
    để nằm trong tiền tố prompt cache dùng chung."""
    heads = bash_heads(allowed)
    listed = ", ".join(f"`{h}`" for h in heads) if heads else "(không có)"
    return f"""\
# Gọi tool không bị chặn quyền

Phiên này chạy nền, không ai duyệt lệnh hộ: lệnh ngoài danh sách bị chặn ngay, mất một lượt.
- Bash chỉ chạy được các lệnh: {listed}.
  Lệnh khác (python3, sed -i, ps, timeout, bash script, claude…) đều bị chặn.
- Mỗi lệnh Bash viết đơn giản: không dùng biến `$X`, `$(…)`, backtick, gán biến môi trường
  trước lệnh (`X=1 cmd`), heredoc (`<<EOF`); nối bằng `&&`/`|` chỉ khi MỌI phần đều trong
  danh sách trên. Cần kết quả lệnh này cho lệnh kia thì chạy hai lượt: KHÔNG
  `readlink -f $(which claude)`, MÀ `which claude` rồi `readlink -f /đường/dẫn/vừa/thấy`.
- Chỉ đọc/ghi trong thư mục làm việc. File tạm (script, output) để trong `{TMP_DIR}/` (git bỏ qua),
  không dùng /tmp. Cần script: tạo bằng Write rồi chạy bằng lệnh build/test được phép.
- Đọc, tìm, sửa file: dùng Read/Grep/Glob/Edit/Write thay cho cat/grep/find/sed.
- Bị chặn rồi thì không thử lại lệnh đó hay biến thể; làm cách khác hoặc ghi vào report_done.
"""


def mcp_prefix(name: str) -> str:
    """Tên MCP server → tiền tố tool ("claude.ai Atlassian" → mcp__claude_ai_Atlassian)."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", name)


def builtin_tools(allowed: list[str], skills: bool = True) -> list[str]:
    """Built-in tool cần cho phiên gọn, suy từ allowed_tools ("Bash(git:*)" → Bash)."""
    out = list(LEAN_BASE_TOOLS)
    for t in allowed:
        name = t.split("(", 1)[0].strip()
        if name and not name.startswith("mcp__") and (skills or name != "Skill"):
            out.append(name)
    return list(dict.fromkeys(out))


def project_mcp_servers(allowed: list[str], project: Path,
                        home: Path | None = None) -> dict[str, dict]:
    """Cấu hình các MCP server mà allowed_tools nhắc tới (mcp__<server> hoặc mcp__<server>__tool).

    Đọc ~/.claude.json (user + project của `project`) và <project>/.mcp.json, sau đè trước.
    Connector claude.ai không có cấu hình cục bộ nên không nạp được ở phiên gọn."""
    wanted = set()
    for t in allowed:
        if t.startswith("mcp__"):
            wanted.add(t.split("(", 1)[0])
    if not wanted:
        return {}
    found: dict[str, dict] = {}

    def add(servers: object) -> None:
        if not isinstance(servers, dict):
            return
        for name, cfg in servers.items():
            prefix = mcp_prefix(name)
            if isinstance(cfg, dict) and any(w == prefix or w.startswith(prefix + "__")
                                             for w in wanted):
                found[name] = cfg

    home = home or Path.home()
    try:
        data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        add(data.get("mcpServers"))
        add(((data.get("projects") or {}).get(str(project)) or {}).get("mcpServers"))
    try:
        add(json.loads((project / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers"))
    except (OSError, ValueError, AttributeError):
        pass
    found.pop("office", None)
    return found


def write_mcp_servers(office_dir: Path, servers: dict[str, dict]) -> Path:
    """Ghi MCP ngoài ra file 0600 (cấu hình có thể chứa token: không đưa vào argv)."""
    path = office_dir / MCP_SERVERS_FILE
    office_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": servers}, f, ensure_ascii=False, indent=1)
    os.chmod(path, 0o600)
    return path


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
               stream_json: bool | None = None, lean: Lean | None = None,
               project: Path | None = None) -> LaunchPlan:
    """Không có `ticket` thì tạo ticket theo phiên (S-<agent>-xxxx), đóng khi phiên kết thúc.

    `stream_json` (mặc định: bật khi có `prompt`): phiên `--print` xuất
    `--output-format stream-json --verbose` để `run-agent` bắt sự kiện rate-limit và ghi usage
    (phiên --print không chạy statusLine). `launch -p` trên terminal tắt cờ này.

    `lean`: thu gọn phiên (xem `Lean`); `project` là thư mục gốc office để tìm cấu hình MCP."""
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
    # Prompt cache chỉ khớp theo điểm đánh dấu: cả phần --append-system-prompt nằm trong MỘT
    # block với system prompt của Claude Code, khác một ký tự là ghi lại cả block. Vì vậy với
    # phiên có prompt (--print), system prompt chỉ gồm phần chung của office (OFFICE.md, luật
    # Bash, quy tắc chung) → giống hệt nhau giữa mọi agent/bước, dùng chung cache. Phần riêng
    # của agent và nội dung ticket đi vào prompt của lượt đầu.
    brief = None if session else ticket_brief(events_path, ticket, roster)
    personal = agent_prompt(agent, ticket, session=session is not None)
    if prompt:
        system_prompt = common_prompt()
        prompt = "\n".join([personal, *([brief, ""] if brief else []), prompt])
    else:
        system_prompt = personal + "\n" + common_prompt()
        if brief:
            system_prompt += "\n" + brief + "\n"
    if allowed_tools is not None:  # phiên của bộ điều phối: chỉ các lệnh trong allowed_tools
        system_prompt = bash_rules(allowed_tools) + "\n" + system_prompt
    if doc.is_file():
        system_prompt = doc.read_text(encoding="utf-8").rstrip() + "\n\n" + system_prompt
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
    # alwaysLoad: tool report_*/ask_director luôn nằm sẵn trong prompt, không bị hoãn sau
    # ToolSearch (mỗi phiên đỡ một lượt chỉ để nạp tool).
    mcp = {"mcpServers": {"office": {"command": sys.executable,
                                     "args": ["-m", "agents_office", "mcp"], "env": env,
                                     "alwaysLoad": True}}}

    mcp_args = [json.dumps(mcp, ensure_ascii=False)]
    lean_args: list[str] = []
    if lean:
        if lean.strict_mcp:
            servers = project_mcp_servers(allowed_tools or [],
                                          Path(project or office_dir.parent))
            if servers:
                mcp_args.append(str(write_mcp_servers(office_dir, servers)))
            lean_args.append("--strict-mcp-config")
            # connector claude.ai (Atlassian, Google…) không nằm trong --mcp-config
            env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
        # một chuỗi cho mỗi flag nhận nhiều giá trị, tránh nuốt đối số phía sau
        lean_args += ["--tools", ",".join(builtin_tools(allowed_tools or [], lean.skills))]
        if not lean.skills:
            lean_args.append("--disable-slash-commands")
        if lean.setting_sources:
            lean_args += ["--setting-sources", lean.setting_sources]
        if lean.disallowed_tools:
            lean_args += ["--disallowedTools", ",".join(lean.disallowed_tools)]
        if lean.model:
            lean_args += ["--model", lean.model]
        if lean.effort:
            lean_args += ["--effort", lean.effort]
        if lean.cache_ttl:
            env[ENV_CACHE_TTL] = lean.cache_ttl

    argv = [claude,
            "--settings", json.dumps(settings, ensure_ascii=False),
            "--mcp-config", *mcp_args,
            "--append-system-prompt", system_prompt,
            # một chuỗi duy nhất: flag này nhận nhiều giá trị, tránh nuốt đối số phía sau
            "--allowedTools", ",".join([*(f"mcp__office__{t}" for t in OFFICE_TOOLS),
                                        *(allowed_tools or [])]),
            *(["--permission-mode", permission_mode] if permission_mode else []),
            *lean_args,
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
