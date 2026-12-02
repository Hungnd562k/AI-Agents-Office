"""Giao việc không cần Jira: mô tả ticket vào prompt, bộ điều phối chạy hết workflow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from textual.widgets import Input, Switch, TextArea

from agents_office import cli, dispatch, events, launch, worktree
from agents_office.app import AgentsOfficeApp
from agents_office.discovery import Discovery, Tool, categorize
from agents_office.dispatch import DispatchConfig, Dispatcher, RunStore
from agents_office.events import EventLogOffice, append_event
from agents_office.models import Role, Stage
from agents_office.office_setup import (BUILTIN_TOOLS, OfficeAnswers, RepoSpec, JiraSpec,
                                        command_heads, default_allowed_tools, dump_config,
                                        final_allowed_tools, load_config, mcp_tool_prefix,
                                        suggested_tools, tool_choices)
from agents_office.roster import Roster
from agents_office.widgets import NewTicketScreen

ROLES = {k: Role(k, k.upper(), k, "#ffffff", (f"việc của {k}",))
         for k in ("lead", "dev", "tester")}
ROSTER = Roster(roles=ROLES,
                people=(("lead", "An", "lead", "P1"), ("dev1", "Bình", "dev", "P2"),
                        ("test", "Hà", "tester", "P3")),
                stages=(Stage("intake", "Tiếp nhận", ("lead",)), Stage("build", "Code", ("dev",)),
                        Stage("test", "QC", ("tester",))),
                name="mini")

# "claude" giả: đóng vai agent, báo cáo qua event log giống MCP server office rồi thoát.
FAKE_CLAUDE = """\
import os, sys
from pathlib import Path
sys.path.insert(0, {src!r})
from agents_office import events
p = Path(os.environ["AGENTS_OFFICE_EVENTS"])
agent, ticket = os.environ["AGENTS_OFFICE_AGENT"], os.environ["AGENTS_OFFICE_TICKET"]
stage = os.environ["AGENTS_OFFICE_STAGE"]
Path(os.environ["FAKE_LOG"]).open("a").write(f"{{stage}} {{agent}} {{os.getcwd()}}\\n")
prompt = sys.argv[-1]
if os.environ.get("FAKE_EXIT") and stage == "build":
    sys.exit(int(os.environ["FAKE_EXIT"]))
if stage == "test":
    flag = Path(os.environ["FAKE_FAIL_ONCE"])
    result = "FAIL" if flag.exists() else "PASS"
    flag.unlink(missing_ok=True)
    events.append_event(p, "qc_result", by=agent, ticket=ticket, result=result)
    events.append_event(p, "handoff", by=agent, ticket=ticket, agent=agent, stage=stage,
                        summary=f"QC {{result}}: nút Lưu sai", kind="qc_" + result.lower())
else:
    events.append_event(p, "handoff", by=agent, ticket=ticket, agent=agent, stage=stage,
                        summary=f"{{stage}} xong, commit abc123")
"""


@pytest.fixture
def office_root(tmp_path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


@pytest.fixture
def fake_claude(tmp_path, monkeypatch) -> Path:
    src = str(Path(__file__).resolve().parents[1] / "src")
    script = tmp_path / "fake_claude"
    script.write_text(f"#!{sys.executable}\n" + FAKE_CLAUDE.format(src=src))
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.setenv("FAKE_FAIL_ONCE", str(tmp_path / "fail-once"))
    return script


def run_until(d: Dispatcher, ticket: str, states=("done", "blocked"), timeout=30.0) -> list[str]:
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lines += d.step()
        if d.office.ticket(ticket).state in states:
            return lines
        time.sleep(0.1)
    raise AssertionError(f"ticket kẹt: {d.office.ticket(ticket)} · {lines}")


def git_repo(path: Path) -> None:
    run = lambda *a: subprocess.run(["git", "-C", str(path), *a], check=True,  # noqa: E731
                                    capture_output=True)
    run("init", "-q", "-b", "main")
    (path / "README.md").write_text("x\n")
    run("add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")


# --------------------------------------------------------- bước 1: nội dung
def test_ticket_description_and_brief(office_root):
    log = office_root / ".office" / "events.jsonl"
    office = EventLogOffice(log, roster=ROSTER)
    t = office.new_ticket("Thêm API tất toán", description="Tất toán trước hạn, lãi không kỳ hạn",
                          auto=True)
    assert (t.description, t.auto) == ("Tất toán trước hạn, lãi không kỳ hạn", True)
    append_event(log, "question_asked", question="Q-1", ticket=t.key, agent="dev1",
                 topic="rounding", location="Fee.cs:10", issue="Làm tròn lên hay xuống?",
                 options=["lên", "xuống"])
    append_event(log, "question_answered", question="Q-1", answer="xuống")
    append_event(log, "handoff", ticket=t.key, agent="dev1", stage="build", summary="commit abc")
    append_event(log, "handoff", ticket=t.key, agent="test", stage="test",
                 summary="QC FAIL: sai lãi", kind="qc_fail")
    brief = launch.ticket_brief(log, t.key, ROSTER)
    assert "Thêm API tất toán" in brief and "Tất toán trước hạn" in brief
    assert "Làm tròn lên hay xuống? → **xuống**" in brief
    assert "Code · Bình (DEV): commit abc" in brief
    assert "⚠ CẦN SỬA" in brief and "Lần bàn giao cuối là FAIL" in brief


def test_launch_puts_brief_after_shared_prefix(office_root):
    log = office_root / ".office" / "events.jsonl"
    (office_root / ".office").mkdir()
    (office_root / ".office" / "OFFICE.md").write_text("# Office chung\n")
    t = EventLogOffice(log, roster=ROSTER).new_ticket("Sửa nút Lưu", description="Nút bị mờ")
    plan = launch.build_plan("dev1", t.key, log, roster=ROSTER, prompt="làm đi", stage="build",
                             allowed_tools=["Bash(dotnet:*)"], permission_mode="acceptEdits")
    sp = plan.argv[plan.argv.index("--append-system-prompt") + 1]
    assert sp.startswith("# Office chung")
    # system prompt chỉ có phần chung → giống hệt nhau giữa các agent/bước (dùng chung cache)
    assert "Bình" not in sp and t.key not in sp
    other = launch.build_plan("test", t.key, log, roster=ROSTER, prompt="khác", stage="test",
                              allowed_tools=["Bash(dotnet:*)"])
    assert other.argv[other.argv.index("--append-system-prompt") + 1] == sp
    prompt = plan.argv[-1]
    assert prompt.index("Bạn là Bình") < prompt.index(f"# Ticket {t.key}: Sửa nút Lưu")
    assert "Nút bị mờ" in prompt and prompt.endswith("\nlàm đi")
    allowed = plan.argv[plan.argv.index("--allowedTools") + 1]
    assert "mcp__office__report_done" in allowed and "Bash(dotnet:*)" in allowed
    assert plan.argv[plan.argv.index("--permission-mode") + 1] == "acceptEdits"
    assert plan.env["AGENTS_OFFICE_STAGE"] == "build"


async def test_new_ticket_form_sends_description_and_auto(office_root):
    log = office_root / ".office" / "events.jsonl"
    office = EventLogOffice(log, roster=ROSTER)
    app = AgentsOfficeApp(office)
    app.office_screen.can_auto = True
    async with app.run_test() as pilot:
        await pilot.press("n")
        await pilot.pause()
        form = app.screen
        assert isinstance(form, NewTicketScreen)
        form.query_one("#t-title", Input).value = "Sửa báo cáo"
        form.query_one("#t-desc", TextArea).text = "Báo cáo tháng trả 500 khi rỗng"
        form.query_one("#t-auto", Switch).value = True
        await pilot.press("ctrl+s")
        await pilot.pause()
    t = office.tickets[-1]
    assert (t.title, t.description, t.auto) == ("Sửa báo cáo", "Báo cáo tháng trả 500 khi rỗng",
                                                True)


def test_cli_ticket(office_root, capsys):
    log = office_root / ".office" / "events.jsonl"
    assert cli.main(["ticket", "Việc A", "-d", "chi tiết", "--auto", "--events", str(log)]) == 0
    key = capsys.readouterr().out.strip()
    t = EventLogOffice(log).ticket(key)
    assert (t.title, t.description, t.auto) == ("Việc A", "chi tiết", True)


# ------------------------------------------------------- bước 2: điều phối
def dispatcher(root: Path, fake: Path | None = None, **cfg) -> Dispatcher:
    config = DispatchConfig(claude=str(fake or "claude"), **{"isolation": "none", **cfg})
    return Dispatcher(root, "proj", root / ".office" / "events.jsonl", ROSTER, config=config)


def test_full_pipeline_with_qc_fail_round(office_root, fake_claude, tmp_path):
    (tmp_path / "fail-once").touch()
    d = dispatcher(office_root, fake_claude)
    t = d.office.new_ticket("Sửa nút Lưu", description="Nút Lưu bị disable sai", auto=True)
    run_until(d, t.key)
    t = d.office.ticket(t.key)
    assert t.state == "done"
    order = [ln.split()[0] for ln in (tmp_path / "fake.log").read_text().splitlines()]
    assert order == ["intake", "build", "test", "build", "test"]
    assert t.qc_fails == 1
    kinds = [h.kind for h in t.handoffs]
    assert kinds == ["done", "done", "qc_fail", "done", "qc_pass"]
    # bản ghi lượt chạy: mỗi lần chạy lại stage có attempt mới, có log + mã thoát
    runs = RunStore(office_root / ".office").records(t.key, "build")
    assert sorted(r.attempt for r in runs) == [1, 2]
    assert all(r.exit_file.read_text() == "0" for r in runs)


def test_manual_tickets_are_left_alone(office_root, fake_claude):
    d = dispatcher(office_root, fake_claude)
    t = d.office.new_ticket("Tự làm tay")  # không auto
    assert d.step() == []
    assert d.office.ticket(t.key).state == "waiting"


def test_nonzero_exit_blocks_then_retry(office_root, fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_EXIT", "3")
    d = dispatcher(office_root, fake_claude)
    t = d.office.new_ticket("Việc lỗi", auto=True)
    run_until(d, t.key, states=("blocked",))
    assert d.office.ticket(t.key).state == "blocked"
    monkeypatch.delenv("FAKE_EXIT")
    d.office.retry(t.key)
    run_until(d, t.key)
    assert d.office.ticket(t.key).state == "done"


def test_too_many_fails_blocks(office_root, fake_claude, tmp_path):
    d = dispatcher(office_root, fake_claude, max_rounds=1)
    t = d.office.new_ticket("Việc khó", auto=True)
    (tmp_path / "fail-once").touch()
    run_until(d, t.key)
    assert d.office.ticket(t.key).state == "blocked"


def test_one_agent_per_role_waits_for_free_agent(office_root):
    """Chỉ một LEAD: ticket thứ hai chờ tới khi LEAD rảnh."""
    started = []

    def spawn(plan, stage, attempt):
        started.append((plan.ticket, plan.agent))
        folder = office_root / ".office" / "runs" / plan.ticket
        folder.mkdir(parents=True, exist_ok=True)
        rec = folder / f"{stage}-{attempt}-{plan.agent}.json"
        rec.write_text(json.dumps({"ticket": plan.ticket, "stage": stage, "attempt": attempt,
                                   "agent": plan.agent, "pid": os.getpid()}))
        return dispatch.Run(plan.ticket, stage, attempt, plan.agent, os.getpid(), rec)

    d = Dispatcher(office_root, "proj", office_root / ".office" / "events.jsonl", ROSTER,
                   config=DispatchConfig(isolation="none"), spawn=spawn)
    a = d.office.new_ticket("A", auto=True)
    b = d.office.new_ticket("B", auto=True)
    d.step()
    d.step()
    assert started == [(a.key, "lead")]
    assert d.office.ticket(b.key).state == "waiting"
    # LEAD xong (mã thoát 0) → A sang Code (dev1), B được LEAD nhận
    (office_root / ".office" / "runs" / a.key / "intake-1-lead.exit").write_text("0")
    d.step()
    d.step()
    assert (b.key, "lead") in started and (a.key, "dev1") in started


def test_lock_allows_one_dispatcher_per_office(office_root):
    d1, d2 = dispatcher(office_root), dispatcher(office_root)
    assert d1.acquire() and not d2.acquire()
    d1.release()
    assert d2.acquire()
    d2.release()


def test_worktree_per_ticket(office_root, fake_claude, tmp_path):
    git_repo(office_root)
    d = dispatcher(office_root, fake_claude, isolation="worktree", branch_prefix="agent/",
                   main_branch="main")
    t = d.office.new_ticket("Việc có git", auto=True)
    run_until(d, t.key)
    cwds = {ln.split()[2] for ln in (tmp_path / "fake.log").read_text().splitlines()}
    wt = worktree.worktrees_root() / "proj" / t.key
    assert cwds == {str(wt)}
    branch = subprocess.run(["git", "-C", str(wt), "branch", "--show-current"],
                            capture_output=True, text=True).stdout.strip()
    assert branch == f"agent/{t.key}"


def test_workspace_of_sub_repos(tmp_path):
    ws = tmp_path / "ws"
    for name in ("api", "web"):
        (ws / name).mkdir(parents=True)
        git_repo(ws / name)
    (ws / "CLAUDE.md").write_text("hướng dẫn\n")
    cwd, note = worktree.prepare(ws, "ws", "DIR-1", branch_prefix="a/", main_branch="main")
    assert (cwd / "api" / "README.md").exists() and (cwd / "web" / "README.md").exists()
    assert (cwd / "CLAUDE.md").read_text() == "hướng dẫn\n"
    assert "2 worktree" in note
    assert worktree.prepare(ws, "ws", "DIR-1")[0] == cwd  # chạy lại: dùng lại


# -------------------------------------------------------------- cấu hình
def test_default_allowed_tools(tmp_path):
    d = Discovery(cli=[Tool("cli", n, categories=categorize(n)) for n in ("glab", "docker", "gh")],
                  mcp=[Tool("mcp", n, status="connected", categories=categorize(n))
                       for n in ("navisoft_jira", "codegraph", "claude.ai Google Drive",
                                 "claude-in-chrome", "claude.ai Atlassian MCP")])
    a = OfficeAnswers(path=tmp_path, name="X", project="p",
                      repos=[RepoSpec("https://gitlab.com/x/api.git")],
                      jira=JiraSpec("https://x.atlassian.net"),
                      build_cmd="(cd api && dotnet build)", test_cmd="dotnet test",
                      extra_tools="Bash(make:*)")
    tools = default_allowed_tools(a, d)
    for want in ("Bash(git:*)", "Bash(dotnet:*)", "Bash(glab:*)", "mcp__navisoft_jira",
                 "mcp__codegraph", "mcp__claude_ai_Atlassian_MCP", "Bash(make:*)"):
        assert want in tools
    for banned in ("Bash(docker:*)", "Bash(gh:*)", "mcp__claude_ai_Google_Drive",
                   "mcp__claude-in-chrome"):
        assert banned not in tools
    assert command_heads("(cd api && dotnet build) ; npm test | tee x") == \
        ["cd", "dotnet", "npm", "tee"]
    assert mcp_tool_prefix("rag-docs") == "mcp__rag-docs"


def _tool_case(tmp_path):
    d = Discovery(cli=[Tool("cli", n, detail="Docker" if n == "docker" else "",
                            categories=categorize(n)) for n in ("glab", "docker", "gh", "which")],
                  mcp=[Tool("mcp", n, detail="stdio", status=s, categories=categorize(n))
                       for n, s in (("navisoft_jira", "connected"), ("codegraph", "configured"),
                                    ("claude.ai Google Drive", "connected"),
                                    ("claude-in-chrome", "connected"), ("broken", "failed"))])
    a = OfficeAnswers(path=tmp_path, name="X", project="p",
                      repos=[RepoSpec("https://gitlab.com/x/api.git")],
                      jira=JiraSpec("https://x.atlassian.net"),
                      build_cmd="(cd api && dotnet build)", test_cmd="dotnet test",
                      extra_tools="Bash(make:*)")
    return a, d


def test_tool_choices_and_suggestions(tmp_path):
    a, d = _tool_case(tmp_path)
    sug = suggested_tools(a, d)
    assert sug == [t for t in default_allowed_tools(a, d) if t != "Bash(make:*)"]
    choices = tool_choices(a, d)
    by = {c.value: c for c in choices}
    assert [c.group for c in choices] == sorted((c.group for c in choices),
                                                key=("builtin", "shell", "mcp").index)
    assert [c.value for c in choices if c.group == "builtin"] == list(BUILTIN_TOOLS)
    assert len(by) == len(choices)                      # không trùng
    readonly = {f"Bash({c}:*)" for c in dispatch.READONLY_SHELL}   # luôn được phép, không hiện
    assert {c.value for c in choices if c.suggested} == set(sug) - readonly
    for shown_not_suggested in ("Bash(docker:*)", "Bash(gh:*)", "mcp__claude_ai_Google_Drive",
                                "mcp__claude-in-chrome", "WebFetch"):
        assert by[shown_not_suggested].suggested is False
    assert by["Bash(docker:*)"].label == "docker — Docker"
    assert by["mcp__codegraph"].label == "codegraph (stdio · configured)"
    assert by["Bash(dotnet:*)"].suggested and by["Bash(git:*)"].suggested
    for absent in ("Bash(which:*)", "mcp__broken", "Bash(make:*)"):  # chỉ đọc / failed / extras
        assert absent not in by
    shell = [c.value for c in choices if c.group == "shell"]
    assert shell[:3] == ["Bash(git:*)", "Bash(ls:*)", "Bash(cat:*)"]
    assert shell[-4:] == ["Bash(docker:*)", "Bash(dotnet:*)", "Bash(gh:*)", "Bash(glab:*)"]

    kept = tool_choices(a, d, selected=["mcp__old", "Read", "Bash(make:*)"])
    old = [c for c in kept if c.value == "mcp__old"]
    assert len(old) == 1 and old[0].group == "mcp" and not old[0].suggested
    assert kept[-1].value == "mcp__old" and "Bash(make:*)" not in {c.value for c in kept}


def test_final_allowed_tools_and_round_trip(tmp_path):
    a, d = _tool_case(tmp_path)
    assert final_allowed_tools(a, d) == default_allowed_tools(a, d)     # chưa chọn → gợi ý
    a.allowed_tools = [t for t in suggested_tools(a, d) if t != "Bash(rg:*)"] + ["Bash(docker:*)"]
    final = final_allowed_tools(a, d)
    assert "Bash(rg:*)" not in final and "Bash(docker:*)" in final
    assert final[-1] == "Bash(make:*)"
    (tmp_path / ".office").mkdir()
    (tmp_path / ".office" / "office.toml").write_text(dump_config(a, final))
    again = load_config(tmp_path)
    assert again.allowed_tools == a.allowed_tools and "Bash(make:*)" not in again.allowed_tools
    assert final_allowed_tools(again, d) == final

    text = dump_config(a, final).split("allowed_tools = ")[0]   # config cũ: không có khóa
    (tmp_path / ".office" / "office.toml").write_text(text)
    assert load_config(tmp_path).allowed_tools is None
    (tmp_path / ".office" / "office.toml").write_text(text + "allowed_tools = []\n")
    assert load_config(tmp_path).allowed_tools is None              # config cũ rỗng → gợi ý

    a.allowed_tools = []
    assert "Chọn ít nhất một công cụ" in " ".join(a.validate())
    a.allowed_tools = None
    assert not any("công cụ" in e for e in a.validate())


def test_dispatch_config_round_trip(tmp_path):
    a = OfficeAnswers(path=tmp_path, name="X", project="p", auto_dispatch=False,
                      permission_mode="auto", extra_tools="Bash(make:*)\nBash(just:*)")
    (tmp_path / ".office").mkdir()
    (tmp_path / ".office" / "office.toml").write_text(dump_config(a, ["Read", "Bash(git:*)"]))
    again = load_config(tmp_path)
    assert (again.auto_dispatch, again.permission_mode, again.extra_tools) == \
        (False, "auto", "Bash(make:*)\nBash(just:*)")
    cfg = dispatch.load_config(tmp_path)
    assert cfg.auto is False and cfg.permission_mode == "auto"
    assert cfg.allowed_tools == ["Read", "Bash(git:*)", "Bash(make:*)", "Bash(just:*)",
                                 *(f"Bash({c}:*)" for c in dispatch.READONLY_SHELL)]
    assert dispatch.load_config(tmp_path / "nope").auto is False  # chưa thiết lập: tự điều phối tắt


def test_run_agent_records_exit_code(tmp_path):
    exit_file = tmp_path / "x.exit"
    rc = dispatch.run_agent([str(exit_file), "--", sys.executable, "-c", "raise SystemExit(4)"])
    assert rc == 4 and exit_file.read_text() == "4"
    assert dispatch.run_agent([str(exit_file), "--", "/khong/co/lenh"]) == 127


def test_events_roundtrip_new_types(tmp_path):
    log = tmp_path / "e.jsonl"
    office = EventLogOffice(log, roster=ROSTER)
    t = office.new_ticket("A", auto=True)
    append_event(log, "stage_started", ticket=t.key, stage="test", assignees=["test"])
    append_event(log, "ticket_returned", ticket=t.key, stage="build", reason="QC FAIL")
    office.tick()
    t = office.ticket(t.key)
    assert (t.state, ROSTER.stages[t.stage].key, t.assignees) == ("waiting", "build", [])
    assert events.EventLogOffice(log, roster=ROSTER).ticket(t.key).stage_runs == {"test": 1}


# ------------------------------------------------------- phiên gọn (đỡ tốn usage)
def test_builtin_tools_from_allowed():
    allowed = ["Read", "Edit", "Bash(git:*)", "Bash(uv:*)", "Skill", "mcp__gitnexus"]
    assert launch.builtin_tools(allowed) == ["ToolSearch", "Read", "Edit", "Bash", "Skill"]
    assert "Skill" not in launch.builtin_tools(allowed, skills=False)


def test_project_mcp_servers_only_those_in_allowed(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    home.mkdir(), proj.mkdir()
    (home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"gitnexus": {"command": "gn"}, "navisoft_jira": {"command": "j"},
                       "office": {"command": "x"}},
        "projects": {str(proj): {"mcpServers": {"rag-docs": {"command": "rag"}}}}}))
    (proj / ".mcp.json").write_text(json.dumps({"mcpServers": {"gitnexus": {"command": "gn2"}}}))
    allowed = ["Read", "mcp__gitnexus", "mcp__rag-docs__search_docs", "mcp__claude_ai_Claude_Docs"]
    servers = launch.project_mcp_servers(allowed, proj, home=home)
    assert servers == {"gitnexus": {"command": "gn2"}, "rag-docs": {"command": "rag"}}


def test_build_plan_lean_session(office_root, monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"gitnexus": {"command": "gn",
                                                                             "env": {"T": "s"}}}}))
    monkeypatch.setattr(Path, "home", lambda: home)
    log = office_root / ".office" / "events.jsonl"
    lean = launch.Lean(model="sonnet", effort="medium")
    plan = launch.build_plan("test", "T-1", log, roster=ROSTER, prompt="x", stage="test",
                             allowed_tools=["Read", "Bash(git:*)", "mcp__gitnexus"], lean=lean,
                             project=office_root)
    argv = plan.argv
    assert "--strict-mcp-config" in argv and plan.env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert argv[argv.index("--tools") + 1] == "ToolSearch,Read,Bash"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--setting-sources") + 1] == "project,local"
    assert "Bash(claude:*)" in argv[argv.index("--disallowedTools") + 1]
    i = argv.index("--mcp-config")
    assert json.loads(argv[i + 1])["mcpServers"].keys() == {"office"}
    servers = Path(argv[i + 2])  # token của MCP ngoài nằm trong file 0600, không trong argv
    assert servers.parent == office_root / ".office" and servers.stat().st_mode & 0o777 == 0o600
    assert json.loads(servers.read_text())["mcpServers"]["gitnexus"]["env"] == {"T": "s"}
    assert not any('"T": "s"' in a for a in argv)
    # không lean: giữ như cũ
    plain = launch.build_plan("test", "T-1", log, roster=ROSTER, prompt="x").argv
    assert "--strict-mcp-config" not in plain and "--model" not in plain


def test_dispatch_lean_defaults_and_overrides(tmp_path):
    cfg = DispatchConfig()
    assert cfg.lean_for("build", "dev").model == "opus"
    assert cfg.lean_for("plan", "lead").model == "sonnet"    # stage đè role lead (opus)
    assert cfg.lean_for("merge", "lead").model == "sonnet"
    assert cfg.lean_for("review", "reviewer").model == "sonnet"
    assert cfg.lean_for("test", "tester").model == "sonnet"
    assert cfg.lean_for("build", "dev").effort == "medium"
    (tmp_path / ".office").mkdir()
    (tmp_path / ".office" / "office.toml").write_text(
        '[dispatch]\nmodel = "haiku"\neffort = "low"\nskills = false\n'
        '[dispatch.models]\nreviewer = "opus"\nbuild = "sonnet"\n')
    cfg = dispatch.load_config(tmp_path)
    assert cfg.lean_for("review", "reviewer").model == "opus"
    assert cfg.lean_for("build", "dev").model == "sonnet"   # stage đè role
    assert cfg.lean_for("test", "tester").model == "haiku"
    assert cfg.lean_for("x", "y").effort == "low" and not cfg.lean_for("x", "y").skills
    (tmp_path / ".office" / "office.toml").write_text('[dispatch]\neffort = ""\n')
    assert dispatch.load_config(tmp_path).lean_for("build", "dev").effort == ""
    (tmp_path / ".office" / "office.toml").write_text("[dispatch]\nlean = false\n")
    assert dispatch.load_config(tmp_path).lean_for("build", "dev") is None


# ------------------------------------------------- cache và lệnh không bị chặn
def test_bash_heads_and_rules():
    allowed = ["Read", "Bash(git:*)", "Bash(npm run:*)", "Bash(make)", "mcp__gitnexus"]
    assert launch.bash_heads(allowed) == ["git", "npm run", "make"]
    rules = launch.bash_rules(allowed)
    assert "`git`, `npm run`, `make`" in rules and launch.TMP_DIR in rules and "$(" in rules


def test_lean_plan_cache_ttl_and_bash_rules_order(office_root):
    log = office_root / ".office" / "events.jsonl"
    (office_root / ".office").mkdir(exist_ok=True)
    (office_root / ".office" / "OFFICE.md").write_text("# Văn phòng X\n")
    plan = launch.build_plan("test", "T-1", log, roster=ROSTER, prompt="x", stage="test",
                             allowed_tools=["Read", "Bash(git:*)"], lean=launch.Lean(),
                             project=office_root)
    assert plan.env[launch.ENV_CACHE_TTL] == "5m"
    sp = plan.argv[plan.argv.index("--append-system-prompt") + 1]
    # phần chung của office (OFFICE.md, quy tắc Bash, quy tắc chung); phần theo agent/ticket
    # nằm ở prompt
    assert sp.index("# Văn phòng X") < sp.index("# Gọi tool không bị chặn") < sp.index("# Văn phòng AI")
    assert "T-1" not in sp and "T-1" in plan.argv[-1]
    plain = launch.build_plan("test", "T-1", log, roster=ROSTER, prompt="x")
    assert launch.ENV_CACHE_TTL not in plain.env
    sp = plain.argv[plain.argv.index("--append-system-prompt") + 1]
    assert "# Gọi tool không bị chặn" not in sp  # phiên gõ tay: người dùng tự duyệt lệnh
    no_ttl = launch.build_plan("test", "T-1", log, roster=ROSTER, prompt="x",
                               lean=launch.Lean(cache_ttl=""), allowed_tools=[])
    assert launch.ENV_CACHE_TTL not in no_ttl.env


def test_dispatch_cache_ttl_config(tmp_path):
    assert DispatchConfig().lean_for("build", "dev").cache_ttl == "5m"
    (tmp_path / ".office").mkdir()
    (tmp_path / ".office" / "office.toml").write_text('[dispatch]\ncache_ttl = "1h"\n')
    assert dispatch.load_config(tmp_path).lean_for("test", "tester").cache_ttl == "1h"


def test_worktree_excludes_agent_tmp(tmp_path):
    import subprocess
    from agents_office import worktree
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    cwd, _ = worktree.prepare(repo, "o", "T-1", root=tmp_path / "wt")
    (cwd / ".agent-tmp").mkdir()
    (cwd / ".agent-tmp" / "x.py").write_text("print(1)")
    status = subprocess.run(["git", "-C", str(cwd), "status", "--porcelain"], capture_output=True,
                            text=True).stdout
    assert ".agent-tmp" not in status
    worktree.exclude_tmp(cwd)  # gọi lại không ghi trùng
    exclude = (repo / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count(".agent-tmp/") == 1


def test_stage_prompt_frugal_rules():
    from agents_office.models import Stage, Ticket
    t = Ticket(key="T-1", title="x", scope=("be",))
    build = dispatch.stage_prompt(t, Stage("build", "Code", ("dev",)), "code", qc=False)
    assert dispatch.FRUGAL_RULES in build and dispatch.STAGE_RULES["build"] in build
    assert "report_done(summary)" in build and "đúng một dòng" in build
    other = dispatch.stage_prompt(t, Stage("qc", "QC", ("test",)), "test", qc=True)
    assert dispatch.FRUGAL_RULES in other and "report_qc" in other
    assert not any(r in other for r in dispatch.STAGE_RULES.values())
