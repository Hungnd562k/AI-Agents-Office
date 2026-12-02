"""Test thiết lập office: dò công cụ, token, sinh workflow/prompt, launch, màn hình hỏi."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from textual.widgets import Button, Input, SelectionList, Switch, TextArea

from agents_office import cli, launch
from agents_office.building import load_building
from agents_office.building_app import BuildingApp, BuildingScreen
from agents_office.discovery import (Discovery, Tool, categorize, discover, discover_skills,
                                     parse_mcp_list)
from agents_office.office_setup import (CLAUDE_MD_BEGIN, CicdSpec, JiraSpec, OfficeAnswers,
                                        RepoSpec, apply_setup, build_workflow, detect_project,
                                        dump_roster, gaps, launch_env, load_config, load_secrets,
                                        render_prompt, resolve_token, sanitize_url, secrets_path,
                                        store_token)
from agents_office.roster import load_roster
from agents_office.setup_screen import SetupResultScreen, SetupScreen

PAT = "glpat-SIEU-BI-MAT-123"
JIRA_PAT = "ATATT-jira-bi-mat"


def tools(*items: tuple[str, str]) -> Discovery:
    d = Discovery()
    for kind, name in items:
        t = Tool(kind, name, status="connected" if kind == "mcp" else "",
                 categories=categorize(name))
        {"mcp": d.mcp, "cli": d.cli, "skill": d.skills}[kind].append(t)
    return d


RICH = tools(("mcp", "navisoft_jira"), ("mcp", "codegraph"), ("cli", "glab"), ("cli", "docker"),
             ("skill", "gitnexus-review"), ("mcp", "claude-in-chrome"))


def full_answers(root: Path) -> OfficeAnswers:
    return OfficeAnswers(
        path=root, name="CD NOVA", project="Tiền gửi có kỳ hạn",
        repos=[RepoSpec("https://gitlab.com/nova/be.git", "BE", token=PAT),
               RepoSpec("https://gitlab.com/nova/fe.git", "FE", token="$FE_TOKEN")],
        jira=JiraSpec("https://nova.atlassian.net", "HDBCD", "dev@nova.vn", token=JIRA_PAT),
        cicd=CicdSpec("GitLab CI", "https://gitlab.com/nova/be/-/pipelines"),
        stack=".NET, Angular", build_cmd="dotnet build", test_cmd="dotnet test",
        database="SQL Server (dev)")


@pytest.fixture
def root(tmp_path) -> Path:
    r = tmp_path / "nova"
    r.mkdir()
    return r


# ------------------------------------------------------------- discovery
def test_parse_mcp_list_drops_targets():
    out = ("Checking MCP server health…\n\n"
           "claude.ai Atlassian MCP: https://mcp.atlassian.com/v2/mcp - ✔ Connected\n"
           "navisoft_jira: /usr/bin/python3 jira.py --token SECRET - ✔ Connected\n"
           "broken: foo - ✗ Failed to connect\n")
    found = parse_mcp_list(out)
    assert [(t.name, t.status, t.scope, t.detail) for t in found] == [
        ("claude.ai Atlassian MCP", "connected", "claude.ai", "http"),
        ("navisoft_jira", "connected", "", "stdio"),
        ("broken", "failed", "", "stdio")]
    assert "SECRET" not in repr(found)
    assert found[0].categories == ("issue",)


def test_discover_reads_files_without_secrets(tmp_path, root):
    home = tmp_path / "home"
    (home / ".claude/skills/db-access").mkdir(parents=True)
    (home / ".claude/skills/db-access/SKILL.md").write_text(
        "---\nname: db-access\ndescription: Đọc database\n---\nbody")
    (home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"rag-docs": {"command": "rag", "env": {"KEY": "lo-lo"}}},
        "projects": {str(root): {"mcpServers": {"gitlab": {"type": "http", "url": "x"}}}}}))
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"playwright": {"command": "p"}}}))

    def runner(*a, **kw):
        return subprocess.CompletedProcess(a, 0, "rag-docs: rag mcp - ✔ Connected\n", "")

    d = discover(root, home=home, which=lambda n: "/bin/x" if n in ("git", "glab") else None,
                 runner=runner)
    assert [t.name for t in d.cli] == ["git", "glab"]
    mcp = {t.name: t for t in d.mcp}
    assert mcp["rag-docs"].status == "connected" and mcp["rag-docs"].scope == "user"
    assert mcp["gitlab"].scope == "project" and mcp["gitlab"].status == "configured"
    assert "playwright" in mcp and mcp["playwright"].categories == ("browser",)
    assert d.skills[0].detail == "Đọc database" and d.skills[0].categories == ("db",)
    assert "lo-lo" not in repr(d)


def test_skills_project_overrides_user(tmp_path, root):
    for base in (tmp_path / "home/.claude/skills/x", root / ".claude/skills/x"):
        base.mkdir(parents=True)
    (tmp_path / "home/.claude/skills/x/SKILL.md").write_text("---\nname: x\n---")
    (root / ".claude/skills/x/SKILL.md").write_text("---\nname: x\ndescription: dự án\n---")
    (s,) = discover_skills(root, tmp_path / "home")
    assert (s.scope, s.detail) == ("project", "dự án")


# --------------------------------------------------------- dò project, token
@pytest.mark.parametrize("raw, clean", [
    ("https://oauth2:glpat-x@gitlab.com/a/b.git", "https://gitlab.com/a/b.git"),
    ("https://user@github.com:8443/a/b", "https://github.com:8443/a/b"),
    ("ssh://git@host/a.git", "ssh://git@host/a.git"),
    ("git@gitlab.com:a/b.git", "git@gitlab.com:a/b.git"),
])
def test_sanitize_url(raw, clean):
    assert sanitize_url(raw) == clean


def test_detect_project_multi_repo(root):
    (root / "pyproject.toml").write_text("")
    (root / "uv.lock").write_text("")
    fe = root / "web"
    fe.mkdir()
    (fe / "package.json").write_text("{}")
    (fe / "angular.json").write_text("{}")
    subprocess.run(["git", "init", "-q", "-b", "develop", str(fe)], check=True)
    subprocess.run(["git", "-C", str(fe), "remote", "add", "origin",
                    "https://oauth2:tok@gitlab.com/nova/fe.git"], check=True)
    info = detect_project(root)
    assert info.stack == ["Python (uv)", "Angular"]
    assert info.test == ["uv run pytest", "(cd web && npm test)"]
    assert [(r.url, r.note) for r in info.repos] == [("https://gitlab.com/nova/fe.git", "web")]
    assert info.main_branch == "develop"


def test_store_and_resolve_tokens():
    store: dict = {}
    assert store_token(store, "nova", "jira", " abc ") == "secret:nova/jira"
    assert store_token(store, "nova", "repo.0", "$GL_TOKEN") == "env:GL_TOKEN"
    assert store_token(store, "nova", "cicd", "", existing="secret:nova/cicd") == "secret:nova/cicd"
    assert store == {"nova": {"jira": "abc"}}
    assert resolve_token("secret:nova/jira", store) == "abc"
    assert resolve_token("env:GL_TOKEN", store, {"GL_TOKEN": "g"}) == "g"


# ------------------------------------------------------------- workflow
def test_minimal_workflow(root):
    r = build_workflow(OfficeAnswers(path=root, name="Mini", project="x", dev_count=1),
                       Discovery())
    assert [s.key for s in r.stages] == ["intake", "build", "review", "test", "close"]
    assert [p[0] for p in r.people] == ["lead", "dev1", "rev", "test"]


def test_full_workflow_uses_installed_tools(root, tmp_path):
    a = full_answers(root)
    r = build_workflow(a, RICH)
    assert [s.key for s in r.stages] == ["intake", "analyze", "build", "review", "test",
                                         "release", "report", "close"]
    duties = {k: " ".join(v.duties) for k, v in r.roles.items()}
    assert "navisoft_jira (mcp)" in duties["lead"] and "navisoft_jira" in duties["reporter"]
    assert "codegraph (mcp)" in duties["analyst"] and "SQL Server (dev)" in duties["analyst"]
    assert "glab (cli)" in duties["release"] and "ask_director" in duties["release"]
    assert "gitnexus-review" in duties["reviewer"] and "claude-in-chrome" in duties["tester"]
    assert "`dotnet test`" in duties["dev"]

    f = tmp_path / "r.toml"
    f.write_text(dump_roster(r), encoding="utf-8")
    back = load_roster(f)
    assert back.stages == r.stages and back.people == r.people
    assert back.roles == r.roles and back.tasks == r.tasks


def test_prompt_is_deterministic_and_has_no_secrets(root):
    a = full_answers(root)
    a.repos[0].token_ref, a.jira.token_ref = "secret:x/repo.0", "secret:x/jira"
    r = build_workflow(a, RICH)
    text = render_prompt(a, RICH, r)
    assert text == render_prompt(a, RICH, r)
    assert PAT not in text and JIRA_PAT not in text
    assert "`$OFFICE_REPO_0_TOKEN`" in text and "`$OFFICE_JIRA_TOKEN`" in text
    assert "Tiền gửi có kỳ hạn" in text and "## Workflow" in text and "`navisoft_jira`" in text
    assert text.count("Chốt contract/interface") == 1   # LEAD ở 2 stage, nhiệm vụ ghi 1 lần
    assert "8. **Đóng** (LEAD): Tích hợp, dọn worktree, đóng ticket" in text


def test_gaps_and_db_client_matching(root):
    a = full_answers(root)            # GitLab + Jira + SQL Server
    d = tools(("cli", "git"), ("cli", "psql"))
    found = " | ".join(gaps(a, d))
    assert "glab" in found and "REST API" in found and "SQL Server (dev)" in found
    r = build_workflow(a, d)
    assert "psql" not in " ".join(r.roles["analyst"].duties)   # psql không dành cho SQL Server
    d.cli.append(Tool("cli", "sqlcmd", categories=categorize("sqlcmd")))
    assert "sqlcmd (cli)" in " ".join(build_workflow(a, d).roles["analyst"].duties)


# ----------------------------------------------------------------- apply
def test_apply_setup_writes_everything(root):
    res = apply_setup(full_answers(root), RICH)
    office = root / ".office"
    config = (office / "office.toml").read_text()
    prompt = (office / "OFFICE.md").read_text()
    for text in (config, prompt, (office / "roster.toml").read_text()):
        assert PAT not in text and JIRA_PAT not in text
    assert 'token = "secret:cd-nova/repo.0"' in config and 'token = "env:FE_TOKEN"' in config
    assert load_secrets() == {"cd-nova": {"repo.0": PAT, "jira": JIRA_PAT}}
    assert stat.S_IMODE(os.stat(secrets_path()).st_mode) == 0o600
    (entry,) = load_building().offices
    assert (entry.key, entry.project, entry.path) == ("cd-nova", "Tiền gửi có kỳ hạn", root)
    assert entry.load_roster().name == "CD NOVA workflow"
    assert res.entry == entry


def test_rerun_keeps_tokens_and_hand_written_roster(root):
    apply_setup(full_answers(root), RICH)
    roster = root / ".office/roster.toml"
    roster.write_text(roster.read_text().split("\n", 1)[1])  # bỏ dòng đầu = người dùng tự sửa
    again = load_config(root)
    assert again.jira.token_ref == "secret:cd-nova/jira" and again.repos[0].token == ""
    again.project = "Mô tả mới"
    res = apply_setup(again, Discovery())
    assert load_secrets()["cd-nova"]["jira"] == JIRA_PAT  # token không bị xóa khi để trống
    assert (root / ".office/roster.generated.toml").exists()
    assert any("Giữ nguyên" in n for n in res.notes)
    assert load_building().offices[0].project == "Mô tả mới"   # cập nhật, không thêm tầng


def test_rerun_overwrites_generated_roster(root):
    apply_setup(full_answers(root), RICH)
    a = load_config(root)
    a.dev_count = 3
    res = apply_setup(a, RICH)
    assert not (root / ".office/roster.generated.toml").exists()
    assert "dev3" in (root / ".office/roster.toml").read_text()
    assert list(res.roster.roles)[:2] == ["lead", "analyst"]   # theo thứ tự pipeline


def test_apply_rejects_key_of_another_office(root, tmp_path):
    apply_setup(OfficeAnswers(path=root, name="A", project="x", key="same"), Discovery())
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="đã thuộc một office khác"):
        apply_setup(OfficeAnswers(path=other, name="B", project="y", key="same"), Discovery())


def test_claude_md_target_keeps_user_content(root):
    (root / "CLAUDE.md").write_text("# Quy ước của repo\n- giữ nguyên\n")
    a = OfficeAnswers(path=root, name="A", project="Dự án A", prompt_target="claude_md")
    apply_setup(a, Discovery())
    a.project = "Dự án A v2"
    apply_setup(a, Discovery())
    text = (root / "CLAUDE.md").read_text()
    assert text.startswith("# Quy ước của repo\n- giữ nguyên\n")
    assert text.count(CLAUDE_MD_BEGIN) == 1 and "Dự án A v2" in text and "Dự án A\n" not in text
    assert not (root / ".office/OFFICE.md").exists()


def test_validation_messages(root):
    a = OfficeAnswers(path=root / "nope", name="", project="", jira=JiraSpec(""),
                      repos=[RepoSpec("không phải url")])
    errors = " | ".join(a.validate())
    for msg in ("không tồn tại", "tên văn phòng", "dự án gì", "URL Jira", "URI repo"):
        assert msg in errors


# ---------------------------------------------------------------- launch
def test_launch_prepends_office_prompt_and_hides_tokens(root, capsys, monkeypatch):
    monkeypatch.setenv("FE_TOKEN", "fe-tok")
    apply_setup(full_answers(root), RICH)
    env = launch_env(root / ".office", environ={"FE_TOKEN": "fe-tok"})
    assert env["OFFICE_JIRA_TOKEN"] == JIRA_PAT and env["JIRA_API_TOKEN"] == JIRA_PAT
    assert env["OFFICE_REPO_1_TOKEN"] == "fe-tok" and env["GITLAB_TOKEN"] == PAT

    plan = launch.build_plan("dev1", None, root / ".office/events.jsonl",
                             roster=load_roster(root / ".office/roster.toml"))
    prompt = plan.argv[plan.argv.index("--append-system-prompt") + 1]
    assert prompt.startswith("# Văn phòng CD NOVA") and "Bạn là Bình" in prompt
    assert plan.secret_env["OFFICE_JIRA_TOKEN"] == JIRA_PAT
    assert plan.env["OFFICE_JIRA_URL"] == "https://nova.atlassian.net"
    blob = json.dumps({"argv": plan.argv, "env": plan.env})
    assert PAT not in blob and JIRA_PAT not in blob

    assert cli.main(["launch", "dev1", "--office", "cd-nova", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert PAT not in out and JIRA_PAT not in out
    assert json.loads(out)["secret_env"]["OFFICE_JIRA_TOKEN"] == "***"


# -------------------------------------------------------------------- UI
def fake_discover(path, use_claude=True):
    return RICH


async def test_add_office_from_building(tmp_path):
    root = Path.cwd()  # conftest chdir vào tmp_path: phím a lấy thư mục hiện tại
    (root / "pyproject.toml").write_text("")
    app = BuildingApp(setup_options={"discover_fn": fake_discover, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.press("a")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen)
        assert screen.query_one("#path", Input).value == str(root)
        assert screen.query_one("#stack", Input).value == "Python"

        screen.query_one("#name", Input).value = "Văn phòng thử"
        screen.query_one("#project", TextArea).text = "Làm tool nội bộ"
        screen.query_one("#jira-on", Switch).value = True
        await pilot.pause()
        screen.query_one("#jira-url", Input).value = "https://x.atlassian.net"
        screen.query_one("#jira-pat", Input).value = JIRA_PAT
        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, SetupResultScreen)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, BuildingScreen)
        assert app.screen.focused.floor.entry.key == "van-phong-thu"
        assert "Làm tool nội bộ" in str(app.screen.focused.floor.project)
    assert JIRA_PAT not in (root / ".office/office.toml").read_text()
    assert "navisoft_jira" in (root / ".office/OFFICE.md").read_text()


async def test_setup_form_shows_errors(tmp_path):
    app = BuildingApp(setup_options={"discover_fn": fake_discover, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.press("a")
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert isinstance(app.screen, SetupScreen)
        assert "dự án gì" in str(app.screen.query_one("#errors").render())
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, BuildingScreen)
        assert load_building().offices == []


async def test_edit_office_prefills_saved_answers(root):
    apply_setup(full_answers(root), RICH)
    app = BuildingApp(setup_options={"discover_fn": fake_discover, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.pause()
        await pilot.press("e")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen) and screen.existing is not None
        assert screen.query_one("#jira-on", Switch).value is True
        assert screen.query_one("#jira-pat", Input).value == ""
        assert "đã lưu" in screen.query_one("#jira-pat", Input).placeholder
        assert screen.answers().jira.token_ref == "secret:cd-nova/jira"


def _ticks(screen) -> dict[str, bool]:
    out = {}
    for sl in screen.query(".tools-list").results(SelectionList):
        chosen = set(sl.selected)
        for i in range(sl.option_count):
            v = sl.get_option_at_index(i).value
            out[v] = v in chosen
    return out


async def test_add_office_tools_panel_ticks_suggestions(tmp_path):
    root = Path.cwd()
    (root / "pyproject.toml").write_text("")
    calls = []

    def counting(path, use_claude=True):
        calls.append(path)
        return RICH

    app = BuildingApp(setup_options={"discover_fn": counting, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.press("a")
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen) and len(calls) == 1
        ticks = _ticks(screen)
        for on in ("Read", "Bash(git:*)", "Bash(pytest:*)", "mcp__codegraph"):
            assert ticks[on] is True
        for off in ("WebFetch", "Bash(docker:*)", "Bash(glab:*)", "mcp__claude-in-chrome"):
            assert ticks[off] is False
        assert "đã tích" in str(screen.query_one("#tools-status").render())

        screen.query_one("#tools-mcp", SelectionList).deselect("mcp__codegraph")
        screen.query_one("#tools-shell", SelectionList).select("Bash(docker:*)")
        screen.query_one("#name", Input).value = "Văn phòng thử"
        screen.query_one("#project", TextArea).text = "Làm tool nội bộ"
        await pilot.pause()
        await pilot.press("ctrl+s")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, SetupResultScreen)
    assert len(calls) == 1                     # submit dùng lại kết quả dò lúc mở màn hình
    allowed = load_config(root).allowed_tools
    assert "mcp__codegraph" not in allowed and "Bash(docker:*)" in allowed
    assert "Bash(git:*)" in allowed


async def test_tools_status_shows_tip_while_scanning(tmp_path):
    import threading

    (Path.cwd() / "pyproject.toml").write_text("")
    gate = threading.Event()

    def slow(path, use_claude=True):
        gate.wait(5)
        return RICH

    app = BuildingApp(setup_options={"discover_fn": slow, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.press("a")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen)
        status = str(screen.query_one("#tools-status").render())
        assert "Đang dò" in status and "💡" in status
        gate.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        status = str(screen.query_one("#tools-status").render())
        assert "đã tích" in status and "💡" not in status


async def test_edit_office_tools_panel_keeps_saved_choice(root):
    a = full_answers(root)
    a.allowed_tools = ["Read", "Bash(git:*)", "mcp__navisoft_jira", "mcp__old"]
    apply_setup(a, RICH)
    app = BuildingApp(setup_options={"discover_fn": fake_discover, "use_claude": False})
    async with app.run_test(size=(150, 60)) as pilot:
        await pilot.pause()
        await pilot.press("e")
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SetupScreen)
        ticks = _ticks(screen)
        assert ticks["mcp__navisoft_jira"] and ticks["mcp__old"] and ticks["Bash(git:*)"]
        assert not ticks["mcp__codegraph"] and not ticks["Edit"]
        assert screen.answers().allowed_tools == ["Read", "Bash(git:*)", "mcp__navisoft_jira",
                                                  "mcp__old"]

        screen.query_one("#tools-suggest", Button).press()
        await pilot.pause()
        ticks = _ticks(screen)
        assert ticks["mcp__codegraph"] and ticks["Edit"] and ticks["Bash(dotnet:*)"]
        assert not ticks["mcp__old"] and not ticks["Bash(docker:*)"]

        for sl in screen.query(".tools-list").results(SelectionList):
            sl.deselect_all()
        screen.query_one("#name", Input).value = "CD NOVA 2"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert isinstance(app.screen, SetupScreen)
        assert "ít nhất một công cụ" in str(screen.query_one("#errors").render())
    assert load_config(root).name == "CD NOVA"   # không ghi file khi lỗi
