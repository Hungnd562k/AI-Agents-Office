"""Usage Claude: parse JSON statusLine, file snapshot, CLI statusline, panel trên hai màn hình."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
import pytest

from agents_office import cli, launch, usage
from agents_office.app import AgentsOfficeApp
from agents_office.building import Building
from agents_office.building_app import BuildingApp
from agents_office.simulator import SimulatedOffice
from agents_office.usage import UsageSnapshot, UsageWindow
from agents_office.widgets import USAGE_EMPTY, UsagePanel, render_usage, usage_color

NOW = datetime(2026, 12, 1, 7, 30, tzinfo=timezone.utc)
RESET_5H = int((NOW + timedelta(hours=2)).timestamp())
RESET_WEEK = int((NOW + timedelta(days=3)).timestamp())


def payload(five=42.0, week=18.0, **extra) -> dict:
    limits = {}
    if five is not None:
        limits["five_hour"] = {"used_percentage": five, "resets_at": RESET_5H}
    if week is not None:
        limits["seven_day"] = {"used_percentage": week, "resets_at": RESET_WEEK}
    return {"session_id": "s", "model": {"display_name": "Opus"}, "rate_limits": limits, **extra}


def snap(five=42.0, week=18.0, updated=NOW, reset_5h=RESET_5H,
         reset_week=RESET_WEEK) -> UsageSnapshot:
    def w(pct, ts):
        return None if pct is None else UsageWindow(pct, datetime.fromtimestamp(ts, timezone.utc))
    return UsageSnapshot(five_hour=w(five, reset_5h), seven_day=w(week, reset_week),
                         updated_at=updated)


# ------------------------------------------------------------------ parse
def test_parse_full_payload():
    s = usage.parse_statusline(payload(), now=NOW)
    assert s.five_hour == UsageWindow(42.0, datetime.fromtimestamp(RESET_5H, timezone.utc))
    assert s.seven_day.used_percentage == 18.0 and s.updated_at == NOW
    assert s.five_hour.resets_at.tzinfo is not None


def test_parse_one_window_missing():
    s = usage.parse_statusline(payload(week=None), now=NOW)
    assert s.five_hour is not None and s.seven_day is None


@pytest.mark.parametrize("bad", [
    None, [], "x", {}, {"rate_limits": None}, {"rate_limits": []}, {"rate_limits": {}},
    {"rate_limits": {"five_hour": {"used_percentage": "42"}}},
    {"rate_limits": {"five_hour": {"used_percentage": True}, "seven_day": 5}},
    {"rate_limits": {"five_hour": {"used_percentage": float("nan")}}},
])
def test_parse_without_usable_rate_limits_is_none(bad):
    assert usage.parse_statusline(bad) is None


def test_parse_resets_at_seconds_millis_and_bad():
    ms = {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": RESET_5H * 1000}}}
    assert usage.parse_statusline(ms).five_hour.resets_at.timestamp() == RESET_5H
    iso = {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": "2026-12-01T09:30Z"}}}
    assert usage.parse_statusline(iso).five_hour.resets_at == NOW + timedelta(hours=2)
    for raw in ("không phải ngày", None, [1], 1e30):
        p = {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": raw}}}
        assert usage.parse_statusline(p).five_hour.resets_at is None


@pytest.mark.parametrize("raw, want", [(-5, 0.0), (150, 100.0), (42, 42.0), (99.5, 99.5)])
def test_parse_clamps_percentage(raw, want):
    assert usage.parse_statusline(payload(five=raw)).five_hour.used_percentage == want


# ------------------------------------------------------------- save/load
def test_usage_path_env_and_default(monkeypatch, tmp_path):
    assert usage.usage_path() == tmp_path / "usage.json"  # conftest
    monkeypatch.delenv(usage.ENV_USAGE)
    assert usage.usage_path() == tmp_path / "config" / "agents-office" / "usage.json"


def test_save_load_roundtrip_atomic(tmp_path):
    target = tmp_path / "nested" / "dir" / "usage.json"
    s = snap(week=None)
    usage.save(s, target)
    assert usage.load(target) == s
    assert [p.name for p in target.parent.iterdir()] == ["usage.json"]  # không sót file tạm
    data = json.loads(target.read_text())
    assert data["seven_day"] is None and data["five_hour"]["resets_at"] == RESET_5H
    usage.save(snap(five=90), target)  # ghi đè
    assert usage.load(target).five_hour.used_percentage == 90


@pytest.mark.parametrize("body", [
    "", "{hỏng", "[]", '{"updated_at": 5}', '{"updated_at": "không phải ngày"}',
    '{"updated_at": "2026-12-01T07:30:00+00:00", "five_hour": null, "seven_day": null}',
    '{"updated_at": "2026-12-01T07:30:00+00:00", "five_hour": {"used_percentage": "x"}}',
])
def test_load_bad_file_is_none(tmp_path, body):
    f = tmp_path / "u.json"
    f.write_text(body)
    assert usage.load(f) is None
    assert usage.load(tmp_path / "không-có.json") is None


def test_load_naive_timestamp_is_utc(tmp_path):
    f = tmp_path / "u.json"
    f.write_text('{"updated_at": "2026-12-01T07:30:00", "five_hour": {"used_percentage": 1}}')
    assert usage.load(f).updated_at == NOW


def test_is_stale():
    s = snap()
    assert not s.is_stale(NOW + timedelta(minutes=15))
    assert s.is_stale(NOW + timedelta(minutes=15, seconds=1))


def test_statusline_text(monkeypatch):
    assert usage.statusline_text({}, None) == "agents-office"
    assert usage.statusline_text({}, snap()) == "5h 42% · tuần 18%"
    monkeypatch.setenv("AGENTS_OFFICE_AGENT", "dev1")
    monkeypatch.setenv("AGENTS_OFFICE_TICKET", "DIR-x")
    assert usage.statusline_text({}, snap(week=None)) == "dev1 · DIR-x · 5h 42%"


# ------------------------------------------------------------------- CLI
def run_statusline(monkeypatch, capsys, stdin: str) -> str:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    assert cli.main(["statusline"]) == 0
    return capsys.readouterr().out


def test_cli_statusline_writes_snapshot(monkeypatch, capsys):
    out = run_statusline(monkeypatch, capsys, json.dumps(payload()))
    assert out.strip() == "5h 42% · tuần 18%"
    s = usage.load()
    assert s.five_hour.used_percentage == 42 and s.seven_day.used_percentage == 18


@pytest.mark.parametrize("stdin", ["", "rác{", "[1,2]", json.dumps({"model": {}})])
def test_cli_statusline_garbage_keeps_old_file(monkeypatch, capsys, stdin):
    usage.save(snap(five=77))
    before = usage.usage_path().read_text()
    out = run_statusline(monkeypatch, capsys, stdin)
    assert out.strip() == "agents-office"
    assert usage.usage_path().read_text() == before


def test_cli_statusline_unwritable_path_still_exits_0(monkeypatch, capsys, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv(usage.ENV_USAGE, str(blocker / "sub" / "usage.json"))
    assert run_statusline(monkeypatch, capsys, json.dumps(payload())).strip()


def test_launch_plan_wires_statusline(tmp_path):
    plan = launch.build_plan("a5", "T-1", tmp_path / "ev.jsonl")
    settings = json.loads(plan.argv[plan.argv.index("--settings") + 1])
    line = settings["statusLine"]
    assert line["type"] == "command" and line["command"].endswith("-m agents_office statusline")


# ----------------------------------------------------------------- render
def test_usage_color_thresholds():
    assert usage_color(69.9) == "#3fbf3f"
    assert usage_color(70) == usage_color(89) == "#d7d700"
    assert usage_color(90) == usage_color(100) == "#e04848"


def test_render_with_data():
    lines = str(render_usage(snap(), NOW)).splitlines()
    assert len(lines) == 2 and all(len(line) <= 40 for line in lines)
    five_at = datetime.fromtimestamp(RESET_5H).strftime("%H:%M")
    week = datetime.fromtimestamp(RESET_WEEK)
    day = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")[week.weekday()]
    assert lines[0] == f"5h    ████░░░░░░   42%  reset {five_at}"
    assert lines[1] == f"Tuần  ██░░░░░░░░   18%  reset {day} {week.strftime('%H:%M')}"


def test_render_full_and_missing_window():
    lines = str(render_usage(snap(five=100, week=None), NOW)).splitlines()
    assert lines[0].startswith("5h    ██████████  100%") and len(lines[0]) <= 40
    assert lines[1] == "Tuần  —"


def test_render_no_data():
    assert str(render_usage(None, NOW)) == USAGE_EMPTY


def test_render_reset_passed():
    s = snap(reset_5h=int((NOW - timedelta(minutes=1)).timestamp()))
    first = str(render_usage(s, NOW)).splitlines()[0]
    assert "đã reset" in first and "42%" not in first


def test_render_stale_is_muted():
    t = render_usage(snap(five=95), NOW + timedelta(hours=1))
    styles = {str(span.style) for span in t.spans}
    assert "#e04848" not in " ".join(styles)  # không còn màu cảnh báo
    assert "95%" in str(t)


# ------------------------------------------------------------------- UI
def check_layout(screen, side_id: str, below_id: str) -> UsagePanel:
    side = screen.query_one(f"#{side_id}")
    panel = screen.query_one("#usage", UsagePanel)
    below = screen.query_one(f"#{below_id}")
    assert side.children[0] is panel
    assert panel.region.height == 4
    assert side.region.contains_region(panel.region)
    assert not panel.region.overlaps(below.region)
    assert below.region.y >= panel.region.bottom and below.region.height > 0
    return panel


@pytest.mark.parametrize("size", [(80, 24), (160, 48)])
async def test_office_screen_has_usage_panel(size):
    real_now = datetime.now(timezone.utc)  # panel so với đồng hồ thật, không phải NOW cố định
    usage.save(snap(updated=real_now, reset_5h=int((real_now + timedelta(hours=2)).timestamp()),
                    reset_week=int((real_now + timedelta(days=3)).timestamp())))
    app = AgentsOfficeApp(SimulatedOffice(seed=1))
    app.office_screen.paused = True
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        panel = check_layout(app.screen, "side", "detail")
        assert "42%" in str(panel.content) and str(panel.border_subtitle).startswith("cập nhật")
        assert not panel.has_class("stale")


@pytest.mark.parametrize("size", [(80, 24), (160, 48)])
async def test_building_screen_has_usage_panel(size):
    app = BuildingApp(Building(name="Tòa test", offices=[]), dispatch=False)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        panel = check_layout(app.screen, "bside", "floor-detail")
        assert str(panel.content) == USAGE_EMPTY and panel.snapshot is None


async def test_usage_panel_refreshes_and_marks_stale():
    app = AgentsOfficeApp(SimulatedOffice(seed=1))
    app.office_screen.paused = True
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        panel = app.screen.query_one(UsagePanel)
        assert panel.snapshot is None
        old = datetime.now(timezone.utc) - timedelta(hours=1)
        usage.save(snap(five=55, updated=old))
        panel.refresh_usage()
        await pilot.pause()
        assert panel.snapshot.five_hour.used_percentage == 55
        assert panel.has_class("stale") and str(panel.border_subtitle).startswith("cũ · ")
