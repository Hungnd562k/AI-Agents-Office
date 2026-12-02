"""Test lớp nối Claude Code: hook, MCP server "office", launch."""

from __future__ import annotations

import io
import json
import threading
import time

import anyio
import pytest
from mcp import Client

from agents_office import cli, hooks, launch, mcp_server
from agents_office.events import EventLogOffice, append_event
from agents_office.models import Status
from agents_office.roster import build_roster

ROSTER = build_roster()
BE = next(a.id for a in ROSTER if a.role.key == "be")
QC = next(a.id for a in ROSTER if a.role.key == "qc")


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "events.jsonl"
    append_event(path, "ticket_created", ticket="T-1", title="Sửa phí", scope=["be"])
    append_event(path, "stage_started", ticket="T-1", stage="build", assignees=[BE])
    return path


def env_for(log, agent=BE, ticket="T-1"):
    return {hooks.ENV_AGENT: agent, hooks.ENV_TICKET: ticket, "AGENTS_OFFICE_EVENTS": str(log)}


def run_hook(log, payload, env=None):
    return hooks.run(io.StringIO(json.dumps(payload)), env=env if env is not None else env_for(log))


# ----------------------------------------------------------------- hooks
@pytest.mark.parametrize("name, inp, expected", [
    ("Bash", {"command": "dotnet test", "description": "Chạy test"}, "$ Chạy test"),
    ("Bash", {"command": "ls"}, "$ ls"),
    ("Edit", {"file_path": "/repo/src/FeeService.cs"}, "Sửa FeeService.cs"),
    ("Read", {"file_path": "/repo/a.cs"}, "Đọc a.cs"),
    ("Grep", {"pattern": "term > 12"}, "Tìm term > 12"),
    ("Agent", {"description": "tra call path"}, "Giao subagent: tra call path"),
    ("mcp__gitnexus__impact", {}, "gitnexus: impact"),
])
def test_describe_tool(name, inp, expected):
    assert hooks.describe_tool(name, inp) == expected


def test_describe_tool_truncates():
    assert len(hooks.describe_tool("Bash", {"command": "x" * 500})) == hooks.TASK_MAX


def test_hook_writes_agent_status(log):
    assert run_hook(log, {"hook_event_name": "PreToolUse", "tool_name": "Edit",
                          "tool_input": {"file_path": "/r/FeeService.cs"}}) == 0
    a = EventLogOffice(log).agent(BE)
    assert (a.status, a.task, a.ticket) == (Status.WORKING, "Sửa FeeService.cs", "T-1")


@pytest.mark.parametrize("payload, status", [
    ({"hook_event_name": "Notification", "message": "Claude needs your permission"}, Status.WAITING),
    ({"hook_event_name": "Stop"}, Status.WAITING),
    ({"hook_event_name": "SessionEnd", "reason": "exit"}, Status.IDLE),
])
def test_hook_lifecycle_statuses(log, payload, status):
    run_hook(log, payload)
    assert EventLogOffice(log).agent(BE).status is status


def test_hook_skips_office_tools_and_unknown_events(log):
    before = log.read_text()
    run_hook(log, {"hook_event_name": "PreToolUse", "tool_name": "mcp__office__ask_director"})
    run_hook(log, {"hook_event_name": "PostToolUse", "tool_name": "Bash"})
    assert log.read_text() == before


def test_hook_without_agent_env_is_noop(log):
    before = log.read_text()
    assert run_hook(log, {"hook_event_name": "Stop"}, env={}) == 0
    assert log.read_text() == before


def test_hook_never_fails_the_session(log, capsys):
    assert hooks.run(io.StringIO("không phải json"), env=env_for(log)) == 0
    assert "agents-office hook" in capsys.readouterr().err


def test_working_hook_keeps_raised_hand_while_question_open(log):
    append_event(log, "question_asked", question="Q-1", ticket="T-1", agent=BE, topic="fee",
                 location="F.cs:1", issue="?", options=["a", "b"], blocking=False)
    run_hook(log, {"hook_event_name": "PreToolUse", "tool_name": "Read",
                   "tool_input": {"file_path": "/r/x.cs"}})
    a = EventLogOffice(log).agent(BE)
    assert a.status is Status.ASKING and a.task == "Đọc x.cs"


# ------------------------------------------------------------ MCP server
@pytest.fixture
def mcp_env(log, monkeypatch):
    for key, value in env_for(log).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(mcp_server, "POLL_SECONDS", 0.02)
    return log


def text(result) -> str:
    return result.content[0].text


async def test_mcp_lists_office_tools(mcp_env):
    async with Client(mcp_server.build_server()) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == set(launch.OFFICE_TOOLS)


async def test_mcp_blocking_ask_waits_for_director(mcp_env):
    def director():
        for _ in range(200):
            office = EventLogOffice(mcp_env)
            if office.open_questions():
                office.answer(office.open_questions()[0].id, "Đổi >= theo spec")
                return
            time.sleep(0.02)

    threading.Thread(target=director).start()
    async with Client(mcp_server.build_server()) as client:
        with anyio.fail_after(10):
            res = await client.call_tool("ask_director", {
                "location": "FeeService.cs:142", "issue": "> hay >=?", "topic": "fee_boundary",
                "options": ["Giữ >", "Đổi >= theo spec"], "suggested": 1,
                "snippet": "if (term > 12)"})
    assert "Đổi >= theo spec" in text(res)
    q = EventLogOffice(mcp_env).ticket("T-1").questions[0]
    assert (q.agent_id, q.tpl.topic, q.blocking, q.tpl.suggested) == (BE, "fee_boundary", True, 1)


async def test_mcp_non_blocking_ask_then_check(mcp_env):
    async with Client(mcp_server.build_server()) as client:
        res = await client.call_tool("ask_director", {
            "location": "a.cs:1", "issue": "?", "topic": "t", "options": ["x", "y"],
            "blocking": False})
        qid = EventLogOffice(mcp_env).open_questions()[0].id
        assert qid in text(res)
        res = await client.call_tool("check_answer", {"question": qid})
        assert "chưa có" in text(res)
        append_event(mcp_env, "question_answered", question=qid, answer="y")
        res = await client.call_tool("check_answer", {"question": qid})
        assert text(res).endswith(": y")


async def test_mcp_ask_reuses_decision(mcp_env):
    append_event(mcp_env, "question_asked", question="Q-0", ticket="T-1", agent=BE,
                 topic="fee", location="a:1", issue="?", options=["a", "b"])
    append_event(mcp_env, "question_answered", question="Q-0", answer="b")
    async with Client(mcp_server.build_server()) as client:
        res = await client.call_tool("ask_director", {
            "location": "b:2", "issue": "?", "topic": "fee", "options": ["a", "b"]})
    assert "Q-0" in text(res) and text(res).endswith("b")
    assert len(EventLogOffice(mcp_env).ticket("T-1").questions) == 1


async def test_mcp_rejects_single_option(mcp_env):
    async with Client(mcp_server.build_server()) as client:
        res = await client.call_tool("ask_director", {
            "location": "a:1", "issue": "?", "topic": "t", "options": ["chỉ một"]})
    assert "2 phương án" in text(res)
    assert EventLogOffice(mcp_env).open_questions() == []


async def test_mcp_reports(mcp_env, monkeypatch):
    async with Client(mcp_server.build_server()) as client:
        await client.call_tool("report_progress", {"task": "Sửa FeeService", "progress": 2,
                                                   "need": 5})
        office = EventLogOffice(mcp_env)
        assert office.agent(BE).task == "Sửa FeeService"
        assert (office.ticket("T-1").progress, office.ticket("T-1").need) == (2, 5)

        await client.call_tool("report_done", {"summary": "commit abc123, 12 test pass"})
        office = EventLogOffice(mcp_env)
        assert office.agent(BE).status is Status.DONE
        assert any("abc123" in line for line in office.tick())

        monkeypatch.setenv(hooks.ENV_AGENT, QC)
        res = await client.call_tool("report_qc", {"result": "maybe", "evidence": ""})
        assert "PASS hoặc FAIL" in text(res)
        await client.call_tool("report_qc", {"result": "fail", "evidence": "case 12 tháng sai"})
        assert EventLogOffice(mcp_env).ticket("T-1").qc_fails == 1


async def test_mcp_without_env_reports_error(log, monkeypatch):
    monkeypatch.delenv(hooks.ENV_AGENT, raising=False)
    async with Client(mcp_server.build_server()) as client:
        res = await client.call_tool("report_progress", {"task": "x"})
    assert res.is_error and "launch" in text(res)


# ---------------------------------------------------------------- launch
def plan_for(log, **kw):
    return launch.build_plan(BE, "T-1", log, **kw)


def test_launch_plan_wires_hooks_mcp_and_prompt(log):
    plan = plan_for(log)
    argv = plan.argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert set(settings["hooks"]) == set(hooks.HOOK_EVENTS)
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "*"
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"].endswith("-m agents_office hook")

    server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["office"]
    assert server["args"] == ["-m", "agents_office", "mcp"]
    assert server["alwaysLoad"] is True  # tool office không bị hoãn sau ToolSearch
    assert server["env"][hooks.ENV_AGENT] == BE and server["env"][hooks.ENV_TICKET] == "T-1"

    prompt = argv[argv.index("--append-system-prompt") + 1]
    assert "T-1" in prompt and "ask_director" in prompt and "BE" in prompt
    assert "report_qc" not in prompt  # chỉ role QC mới có
    assert plan.env["AGENTS_OFFICE_EVENTS"] == str(log.resolve())
    assert "--print" not in argv


def test_launch_print_mode_and_extra_args(log):
    argv = plan_for(log, prompt="sửa bug", extra=["--model", "sonnet"]).argv
    assert argv[-3:-1] == ["--print", "--"]
    assert argv[-1].startswith("# Vai trò của bạn") and argv[-1].endswith("\nsửa bug")
    assert argv[argv.index("--model") + 1] == "sonnet"


def test_launch_qc_prompt_mentions_report_qc(log):
    plan = launch.build_plan(QC, "T-1", log)
    assert "report_qc" in plan.argv[plan.argv.index("--append-system-prompt") + 1]


def test_launch_unknown_agent(log):
    with pytest.raises(ValueError, match="không có agent"):
        launch.build_plan("zz", "T-1", log)


def test_cli_launch_dry_run(log, capsys):
    assert cli.main(["launch", BE, "--ticket", "T-1", "--events", str(log), "--dry-run",
                     "--", "--model", "sonnet"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["env"][hooks.ENV_AGENT] == BE
    assert out["argv"][-2:] == ["--model", "sonnet"]
