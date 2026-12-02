"""Test đội hình cấu hình được, ticket theo phiên, và tô màu code theo đuôi file."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agents_office import cli, hooks, launch
from agents_office.app import AgentsOfficeApp
from agents_office.events import EventLogOffice, append_event
from agents_office.models import Status
from agents_office.roster import (DEFAULT_ROSTER, DEFAULT_ROSTER_PATH, ENV_ROSTER, RosterError,
                                  load_roster, resolve_roster, roster_template)
from agents_office.widgets import PipelineBar, lexer_for, split_location


@pytest.fixture
def template(tmp_path) -> Path:
    path = tmp_path / "team.toml"
    path.write_text(roster_template(), encoding="utf-8")
    return path


def write_toml(tmp_path, body: str) -> Path:
    path = tmp_path / "bad.toml"
    path.write_text(body, encoding="utf-8")
    return path


MINIMAL = """
[[roles]]
key = "dev"
title = "Dev"
[[people]]
name = "A"
role = "dev"
[[stages]]
key = "build"
roles = ["dev"]
"""


# ----------------------------------------------------------------- roster
def test_default_roster_keeps_cd_nova_ai_ids():
    agents = DEFAULT_ROSTER.build_agents()
    assert [a.id for a in agents[:3]] == ["a0", "a1", "a2"]
    assert agents[0].role.key == "lead"
    assert DEFAULT_ROSTER.rooms[0] == "Phòng Điều phối"
    assert DEFAULT_ROSTER.source is None


def test_template_loads(template):
    r = load_roster(template)
    assert r.name == "Python app team" and r.source == template.resolve()
    assert [a.id for a in r.build_agents()] == ["lead", "dev1", "dev2", "rev", "test"]
    assert [s.key for s in r.stages] == ["plan", "build", "review", "test", "merge"]
    assert r.rooms == ["Phòng Điều phối", "Khu Dev", "Review & Test"]
    assert r.task_for(r.stages[2], "reviewer") == "Review diff"
    assert r.stage_for_role("tester") == 3
    assert r.stage_for_role("không-có") == 0


def test_minimal_roster_fills_defaults(tmp_path):
    r = load_roster(write_toml(tmp_path, MINIMAL))
    (a,) = r.build_agents()
    assert (a.id, a.role.label, a.room) == ("a0", "DEV", "Dev")
    assert r.stages[0].label == "build"


@pytest.mark.parametrize("body, msg", [
    ("không phải toml =", "bad.toml"),
    (MINIMAL.replace('role = "dev"', 'role = "qa"'), "role 'qa' không khai báo"),
    (MINIMAL.replace('roles = ["dev"]', 'roles = ["qa"]'), "role không khai báo: qa"),
    (MINIMAL + '[[people]]\nid = "a0"\nname = "B"\nrole = "dev"\n', "id nhân viên 'a0' bị trùng"),
    (MINIMAL.split("[[people]]")[0], "cần ít nhất một [[people]]"),
    (MINIMAL.replace('title = "Dev"', ""), "thiếu 'title'"),
])
def test_roster_validation(tmp_path, body, msg):
    with pytest.raises(RosterError, match=msg.replace("[", r"\[")):
        load_roster(write_toml(tmp_path, body))


def test_resolve_order(template, tmp_path, monkeypatch):
    assert resolve_roster() is DEFAULT_ROSTER
    DEFAULT_ROSTER_PATH.parent.mkdir()
    DEFAULT_ROSTER_PATH.write_text(MINIMAL, encoding="utf-8")
    assert len(resolve_roster().people) == 1  # .office/roster.toml
    monkeypatch.setenv(ENV_ROSTER, str(template))
    assert len(resolve_roster().people) == 5  # biến môi trường thắng file mặc định
    assert len(resolve_roster(write_toml(tmp_path, MINIMAL)).people) == 1  # --roster thắng


def test_cli_roster_init_and_list(capsys):
    assert cli.main(["roster", "--init"]) == 0
    assert DEFAULT_ROSTER_PATH.exists()
    assert cli.main(["roster", "--init"]) == 1
    assert cli.main(["roster", "--init", "--force"]) == 0
    capsys.readouterr()
    assert cli.main(["roster"]) == 0
    out = capsys.readouterr().out
    assert "Python app team" in out and "dev1" in out and "Kế hoạch[lead]" in out


# ---------------------------------------------------- event log + roster
def test_event_log_uses_custom_roster(template, tmp_path):
    log = tmp_path / "ev.jsonl"
    append_event(log, "ticket_created", ticket="T-1", title="x")
    append_event(log, "stage_started", ticket="T-1", stage="review", assignees=["rev"])
    append_event(log, "stage_started", ticket="T-1", stage="analyze", assignees=["rev"])
    office = EventLogOffice(log, roster=load_roster(template))
    assert office.roster.stages[office.ticket("T-1").stage].key == "review"
    assert office.agent("rev").task == "Review diff"
    assert any("stage không hợp lệ analyze" in line for line in office.tick())


async def test_app_draws_custom_roster(template, tmp_path):
    office = EventLogOffice(tmp_path / "ev.jsonl", roster=load_roster(template))
    app = AgentsOfficeApp(office)
    app.office_screen.paused = True
    async with app.run_test() as pilot:
        await pilot.pause()
        assert len(app.office_screen.desks) == 5
        assert "Python app team" in app.office_screen.sub_title
        assert "Kế hoạch" in str(app.screen.query_one(PipelineBar).render())


# ------------------------------------------------------- ticket theo phiên
def test_launch_without_ticket_plans_session_ticket(template, tmp_path):
    roster = load_roster(template)
    plan = launch.build_plan("rev", None, tmp_path / "ev.jsonl", roster=roster,
                             prompt="Review   thay đổi\nmới nhất")
    assert plan.ticket.startswith("S-rev-") and plan.session is not None
    assert plan.session.title == "Review thay đổi mới nhất"
    assert plan.session.stage == "review" and plan.session.scope == ["reviewer"]
    assert plan.env[hooks.ENV_SESSION_TICKET] == "1"
    assert plan.env[hooks.ENV_TICKET] == plan.ticket
    assert plan.env[ENV_ROSTER] == str(template.resolve())
    prompt = plan.argv[-1]  # phiên --print: phần riêng của agent nằm trong prompt
    assert "phiên làm việc tự do" in prompt and "Review code" in prompt
    interactive = launch.build_plan("rev", None, tmp_path / "ev.jsonl", roster=roster)
    sp = interactive.argv[interactive.argv.index("--append-system-prompt") + 1]
    assert "phiên làm việc tự do" in sp and "Review code" in sp


def test_launch_with_ticket_has_no_session(tmp_path):
    plan = launch.build_plan("a5", "T-1", tmp_path / "ev.jsonl", roster=DEFAULT_ROSTER)
    assert plan.session is None and hooks.ENV_SESSION_TICKET not in plan.env
    assert ENV_ROSTER not in plan.env  # đội hình mặc định: không cần truyền file


def test_session_ticket_lifecycle(template, tmp_path):
    roster = load_roster(template)
    log = tmp_path / "ev.jsonl"
    plan = launch.build_plan("dev1", None, log, roster=roster)
    launch.open_session_ticket(plan, log)

    office = EventLogOffice(log, roster=roster)
    t = office.ticket(plan.ticket)
    assert t.state == "active" and t.assignees == ["dev1"]
    assert roster.stages[t.stage].key == "build"

    env = {**plan.env}
    hooks.run(io.StringIO(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit",
                                      "tool_input": {"file_path": "/r/app.py"}})), env=env)
    hooks.run(io.StringIO(json.dumps({"hook_event_name": "SessionEnd"})), env=env)

    office = EventLogOffice(log, roster=roster)
    assert office.ticket(plan.ticket).state == "done"
    assert office.agent("dev1").status is Status.IDLE
    assert office.agent("dev1").done_count == 1


def test_session_end_does_not_close_real_ticket(tmp_path):
    log = tmp_path / "ev.jsonl"
    append_event(log, "ticket_created", ticket="T-1", title="x")
    append_event(log, "stage_started", ticket="T-1", stage="build", assignees=["a5"])
    plan = launch.build_plan("a5", "T-1", log, roster=DEFAULT_ROSTER)
    hooks.run(io.StringIO(json.dumps({"hook_event_name": "SessionEnd"})), env=plan.env)
    assert EventLogOffice(log, roster=DEFAULT_ROSTER).ticket("T-1").state == "active"


def test_ticket_done_with_open_question_warns(tmp_path):
    log = tmp_path / "ev.jsonl"
    append_event(log, "ticket_created", ticket="T-1", title="x")
    append_event(log, "question_asked", question="Q-1", ticket="T-1", agent="a5", topic="t",
                 location="a:1", issue="?", options=["a", "b"])
    append_event(log, "ticket_done", ticket="T-1", reason="phiên kết thúc")
    lines = EventLogOffice(log, roster=DEFAULT_ROSTER).tick()
    assert any("hoàn tất" in line and "chưa trả lời" in line for line in lines)


def test_cli_launch_dry_run_without_ticket(template, tmp_path, capsys):
    log = tmp_path / "ev.jsonl"
    assert cli.main(["launch", "dev2", "--roster", str(template), "--events", str(log),
                     "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["session"] is True and out["ticket"].startswith("S-dev2-")
    assert not log.exists()  # dry-run không ghi gì


def test_cli_launch_unknown_agent_lists_custom_roster(template, capsys):
    assert cli.main(["launch", "a5", "--roster", str(template), "--dry-run"]) == 1
    assert "dev1=Bình(DEV)" in capsys.readouterr().err


# ------------------------------------------------------------------ lexer
@pytest.mark.parametrize("location, expected", [
    ("FeeService.cs:142", ("FeeService.cs", 142)),
    ("src/app.py:7", ("src/app.py", 7)),
    ("contract_search.feature:—", ("contract_search.feature", None)),
    ("README.md", ("README.md", None)),
])
def test_split_location(location, expected):
    assert split_location(location) == expected


@pytest.mark.parametrize("location, lexer", [
    ("FeeService.cs:142", "csharp"),
    ("src/agents_office/app.py:10", "python"),
    ("pyproject.toml:3", "toml"),
    ("không rõ:—", "text"),
])
def test_lexer_for(location, lexer):
    assert lexer_for(location) == lexer
