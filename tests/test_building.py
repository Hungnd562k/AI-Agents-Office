"""Test tòa nhà: file cấu hình, CLI `building`, `launch --office`, và màn hình tòa nhà."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents_office import cli
from agents_office.app import OfficeScreen
from agents_office.building import (Building, BuildingError, OfficeEntry, default_building_path,
                                    load_building, save_building)
from agents_office.building_app import BuildingApp, BuildingScreen, FloorView, render_floor_detail
from agents_office.events import append_event
from agents_office.roster import DEFAULT_ROSTER_PATH, roster_template
from agents_office.simulator import SimulatedOffice
from agents_office.widgets import QuestionScreen


def make_service(tmp_path: Path, name: str, team: bool = False) -> Path:
    root = tmp_path / name
    root.mkdir()
    if team:
        (root / DEFAULT_ROSTER_PATH).parent.mkdir()
        (root / DEFAULT_ROSTER_PATH).write_text(roster_template(), encoding="utf-8")
    return root


def ask_in(root: Path, agent: str = "dev1", qid: str = "Q-1") -> None:
    log = root / ".office" / "events.jsonl"
    append_event(log, "ticket_created", ticket="T-1", title="x")
    append_event(log, "stage_started", ticket="T-1", stage="build", assignees=[agent])
    append_event(log, "question_asked", question=qid, ticket="T-1", agent=agent, topic="t",
                 location="app.py:3", issue="Giữ hay đổi?", options=["giữ", "đổi"])


@pytest.fixture
def two_offices(tmp_path) -> Building:
    app_dir = make_service(tmp_path, "app-suite", team=True)
    nova = make_service(tmp_path, "nova")
    b = Building(name="Tòa test", offices=[
        OfficeEntry("app", "App team", app_dir, project="TUI Python"),
        OfficeEntry("nova", "CD_NOVA_AI", nova, project="Tiền gửi .NET + Angular"),
        OfficeEntry("gone", "Phòng ma", tmp_path / "không-có", project="đã xóa"),
    ])
    save_building(b, default_building_path())
    return load_building()


# ------------------------------------------------------------------- file
def test_missing_building_is_empty():
    b = load_building()
    assert b.offices == [] and b.source == default_building_path()


def test_roundtrip_and_defaults(two_offices, tmp_path):
    app, nova, gone = two_offices.offices
    assert two_offices.name == "Tòa test"
    assert app.project == "TUI Python" and app.path == tmp_path / "app-suite"
    assert app.events_path == tmp_path / "app-suite/.office/events.jsonl"
    assert app.load_roster().name == "Python app team"   # .office/roster.toml của chính office
    assert nova.roster_path is None and nova.load_roster().name == "CD_NOVA_AI"
    with pytest.raises(BuildingError, match="không thấy thư mục"):
        gone.open()


def test_relative_paths_resolve_from_building_file(tmp_path):
    make_service(tmp_path, "svc")
    f = tmp_path / "b.toml"
    f.write_text('[[offices]]\nkey = "svc"\npath = "svc"\nevents = "logs/svc.jsonl"\n')
    (o,) = load_building(f).offices
    assert o.path == tmp_path / "svc" and o.events_path == tmp_path / "logs/svc.jsonl"
    assert o.name == "svc"


@pytest.mark.parametrize("body, msg", [
    ('[[offices]]\npath = "x"\n', "thiếu 'key'"),
    ('[[offices]]\nkey = "a"\npath = "x"\n[[offices]]\nkey = "a"\npath = "y"\n', "bị trùng"),
    ("không phải toml", "b.toml"),
])
def test_building_validation(tmp_path, body, msg):
    f = tmp_path / "b.toml"
    f.write_text(body)
    with pytest.raises(BuildingError, match=msg):
        load_building(f)


# -------------------------------------------------------------------- CLI
def test_cli_building_add_list_remove(tmp_path, capsys):
    root = make_service(tmp_path, "My Service", team=True)
    assert cli.main(["building", "add", str(root), "--project", "Dịch vụ thử"]) == 0
    assert cli.main(["building", "add", str(root)]) == 1          # key trùng
    assert cli.main(["building", "add", str(tmp_path / "nope")]) == 1
    (o,) = load_building().offices
    assert (o.key, o.name, o.project) == ("my-service", "My Service", "Dịch vụ thử")

    capsys.readouterr()
    assert cli.main(["building"]) == 0
    out = capsys.readouterr().out
    assert "Tầng 1" in out and "Dịch vụ thử" in out and "Python app team" in out

    assert cli.main(["building", "remove", "my-service"]) == 0
    assert cli.main(["building", "remove", "my-service"]) == 1
    assert load_building().offices == []


def test_cli_launch_with_office(two_offices, tmp_path, capsys):
    assert cli.main(["launch", "dev1", "--office", "app", "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    root = tmp_path / "app-suite"
    assert out["cwd"] == str(root)
    assert out["env"]["AGENTS_OFFICE_EVENTS"] == str(root / ".office/events.jsonl")
    assert out["env"]["AGENTS_OFFICE_ROSTER"] == str(root / DEFAULT_ROSTER_PATH)
    assert cli.main(["launch", "dev1", "--office", "khong-co", "--dry-run"]) == 1
    assert "không có office 'khong-co'" in capsys.readouterr().err


# --------------------------------------------------------------------- UI
def floor_titles(app: BuildingApp) -> list[str]:
    return [str(v.border_title) for v in app.screen.query(FloorView)]


async def test_building_shows_floors_top_down(two_offices):
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, BuildingScreen)
        assert floor_titles(app) == ["Tầng 3 · Phòng ma", "Tầng 2 · CD_NOVA_AI",
                                     "Tầng 1 · App team"]
        assert app.screen.focused.floor.number == 3
        await pilot.press("down")
        floor = app.screen.selected
        assert floor.number == 2
        detail = str(render_floor_detail(floor))
        assert "Tiền gửi .NET + Angular" in detail and "launch a0 --office nova" in detail


async def test_enter_floor_and_come_back(two_offices):
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, OfficeScreen)
        assert app.screen.title == "Tầng 1 · App team"
        assert len(app.screen.desks) == 5
        await pilot.press("b")
        await pilot.pause()
        assert isinstance(app.screen, BuildingScreen)
        assert app.screen.focused.floor.number == 1


async def test_broken_floor_does_not_open(two_offices):
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("enter")  # tầng 3: thư mục không tồn tại
        await pilot.pause()
        assert isinstance(app.screen, BuildingScreen)


async def test_inbox_answers_question_of_any_floor(two_offices, tmp_path):
    ask_in(tmp_path / "app-suite")
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        assert app.screen.inbox.row_count == 1
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, QuestionScreen)
        await pilot.press("2")
        await pilot.pause()
        assert app.screen.inbox.row_count == 0
    last = json.loads((tmp_path / "app-suite/.office/events.jsonl").read_text().splitlines()[-1])
    assert (last["type"], last["answer"]) == ("question_answered", "đổi")


async def test_new_question_while_in_lobby_appears(two_offices, tmp_path):
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        screen = app.screen
        ask_in(tmp_path / "app-suite", qid="Q-9")
        screen._poll()
        await pilot.pause()
        assert screen.inbox.row_count == 1
        assert any("Q-9" in line for line in screen.floors[0].backlog)


async def test_empty_building_has_demo_floor():
    app = BuildingApp(Building())
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        (floor,) = app.screen.floors
        assert floor.number == 0 and isinstance(floor.office, SimulatedOffice)
        assert floor_titles(app) == ["Tầng trệt · Phòng mẫu (giả lập)"]


async def test_reload_picks_up_new_office(two_offices, tmp_path):
    app = BuildingApp(two_offices)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        assert len(app.screen.floors) == 3
        assert cli.main(["building", "add", str(make_service(tmp_path, "web")),
                         "--project", "Web"]) == 0
        await pilot.press("r")
        await pilot.pause()
        assert floor_titles(app)[0] == "Tầng 4 · web"
        await pilot.press("down")
        assert app.screen.selected.number == 3
