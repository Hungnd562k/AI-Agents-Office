"""Usage từ phiên `claude -p --output-format stream-json` (DIR-5e2305) và lệnh `usage`.

tests/fixtures/stream_json_sample.jsonl là mẫu TỔNG HỢP, nhưng `rate_limit_info` theo schema QC
đọc từ mã claude 2.1.333 (số liệu trong `unifiedWindows`, utilization là tỉ lệ 0..1, resetsAt
giây); chưa có mẫu từ phiên thật — QC xác minh lại bằng một phiên `claude -p` thật.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agents_office import cli, dispatch, launch, usage
from agents_office.usage import UsageSnapshot, UsageWindow
from agents_office.widgets import USAGE_EMPTY

FIXTURE = Path(__file__).parent / "fixtures" / "stream_json_sample.jsonl"
NOW = datetime(2026, 12, 1, 7, 30, tzinfo=timezone.utc)
RESET_5H = datetime.fromtimestamp(1830000000, timezone.utc)
RESET_WEEK = datetime.fromtimestamp(1830300000, timezone.utc)


def sample() -> list[dict]:
    return [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]


def rl(kind="five_hour", util=0.42, reset=1830000000, **extra) -> dict:
    info = {"status": "allowed", "rateLimitType": kind, "resetsAt": reset,
            "utilization": util, **extra}
    return {"type": "rate_limit_event", "rate_limit_info": info}


# ------------------------------------------------------------ parse_stream_event
def test_parse_fixture_events():
    snaps = [s for s in (usage.parse_stream_event(e, now=NOW) for e in sample()) if s]
    assert len(snaps) == 2
    assert snaps[0] == UsageSnapshot(UsageWindow(42.0, RESET_5H), UsageWindow(17.0, RESET_WEEK), NOW)
    assert snaps[1] == UsageSnapshot(UsageWindow(43.0, RESET_5H), UsageWindow(25.0, RESET_WEEK), NOW)


def unified(status="allowed", five=(0.42, 1830000000), week=(0.17, 1830300000), **top) -> dict:
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five[0], "resetsAt": five[1]}
    if week is not None:
        windows["seven_day"] = {"utilization": week[0], "resetsAt": week[1]}
    info = {"status": status, "resetsAt": 1830000000, "rateLimitType": "five_hour",
            "isUsingOverage": False, "unifiedWindows": windows, **top}
    return {"type": "rate_limit_event", "rate_limit_info": info}


def test_parse_allowed_event_with_only_unified_windows():
    """Trường hợp QC tái hiện: status=allowed, không có utilization cấp trên."""
    s = usage.parse_stream_event(unified(), now=NOW)
    assert s == UsageSnapshot(UsageWindow(42.0, RESET_5H), UsageWindow(17.0, RESET_WEEK), NOW)


def test_parse_unified_windows_always_ratio():
    # vượt giới hạn: 1.02 là tỉ lệ → kẹp 100%, không phải 1.02%; 1.0 → 100%; 0 → 0%
    s = usage.parse_stream_event(unified(status="rejected", five=(1.02, 1830000000),
                                         week=(1.0, 1830300000)))
    assert s.five_hour.used_percentage == 100.0 and s.seven_day.used_percentage == 100.0
    assert usage.parse_stream_event(unified(five=(0, 1830000000))).five_hour.used_percentage == 0


def test_parse_unified_windows_partial_and_bad_values():
    s = usage.parse_stream_event(unified(week=None))
    assert s.five_hour.used_percentage == 42.0 and s.seven_day is None
    s = usage.parse_stream_event(unified(week=("0.3", 1830300000)))
    assert s.seven_day is None
    s = usage.parse_stream_event(unified(five=(0.5, None)))
    assert s.five_hour == UsageWindow(50.0, None)


def test_parse_unified_preferred_over_top_level():
    s = usage.parse_stream_event(unified(rateLimitType="seven_day", utilization=0.99))
    assert s.five_hour.used_percentage == 42.0 and s.seven_day.used_percentage == 17.0


def test_parse_falls_back_to_top_level_when_unified_unusable():
    for windows in ({}, {"five_hour": {"resetsAt": 1830000000}}, [], None):
        ev = rl(kind="seven_day", util=0.91, unifiedWindows=windows)
        s = usage.parse_stream_event(ev)
        assert s.five_hour is None and s.seven_day.used_percentage == 91.0, windows
    no_util = unified(five=None, week=None)
    assert usage.parse_stream_event(no_util) is None


@pytest.mark.parametrize("util, want", [(0, 0.0), (0.5, 50.0), (1, 100.0), (1.0, 100.0),
                                        (42, 42.0), (150, 100.0), (-0.1, 0.0)])
def test_parse_utilization_scale(util, want):
    assert usage.parse_stream_event(rl(util=util)).five_hour.used_percentage == want


def test_parse_reset_millis_and_missing():
    assert usage.parse_stream_event(rl(reset=1830000000000)).five_hour.resets_at == RESET_5H
    assert usage.parse_stream_event(rl(reset=None)).five_hour.resets_at is None


@pytest.mark.parametrize("bad", [
    None, [], "x", {}, {"type": "assistant"}, {"type": "rate_limit_event"},
    {"type": "rate_limit_event", "rate_limit_info": []},
    rl(kind="seven_day_opus"), rl(kind="overage"), rl(kind=None),
    rl(util=None), rl(util="0.4"), rl(util=True), rl(util=float("nan")),
    {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected",
                                                     "rateLimitType": "five_hour"}},
])
def test_parse_unusable_event_is_none(bad):
    assert usage.parse_stream_event(bad) is None


# ------------------------------------------------------------------ merge
def w(pct, reset):
    return UsageWindow(pct, reset)


def test_merge_keeps_other_window_until_reset():
    old = UsageSnapshot(w(10, NOW + timedelta(hours=1)), w(20, NOW + timedelta(days=2)),
                        NOW - timedelta(minutes=5))
    new = UsageSnapshot(w(30, NOW + timedelta(hours=1)), None, NOW)
    assert usage.merge(old, new) == UsageSnapshot(new.five_hour, old.seven_day, NOW)
    assert usage.merge(None, new) is new


def test_merge_drops_window_already_reset():
    old = UsageSnapshot(w(90, NOW - timedelta(seconds=1)), w(20, None), NOW - timedelta(hours=6))
    new = UsageSnapshot(None, w(25, NOW + timedelta(days=2)), NOW)
    merged = usage.merge(old, new)
    assert merged.five_hour is None and merged.seven_day.used_percentage == 25
    # cửa sổ cũ không có giờ reset: giữ lại
    assert usage.merge(old, UsageSnapshot(w(5, None), None, NOW)).seven_day == old.seven_day


def test_update_merges_under_lock(tmp_path):
    path = tmp_path / "u" / "usage.json"
    usage.update(UsageSnapshot(w(10, NOW + timedelta(hours=1)), w(20, NOW + timedelta(days=2)),
                               NOW - timedelta(minutes=1)), path)
    merged = usage.update(UsageSnapshot(w(30, NOW + timedelta(hours=1)), None, NOW), path)
    assert usage.load(path) == merged
    assert merged.five_hour.used_percentage == 30 and merged.seven_day.used_percentage == 20
    assert (tmp_path / "u" / "usage.json.lock").exists()


# ------------------------------------------------------------ build_plan
def test_build_plan_stream_json_only_for_print(tmp_path):
    ev = tmp_path / "ev.jsonl"
    argv = launch.build_plan("a5", "T-1", ev, prompt="làm việc").argv
    i = argv.index("--output-format")
    assert argv[i:i + 3] == ["--output-format", "stream-json", "--verbose"]
    assert argv[-3:-1] == ["--print", "--"] and argv[-1].endswith("\nlàm việc")
    assert i < argv.index("--print")
    assert "--output-format" not in launch.build_plan("a5", "T-1", ev).argv
    plain = launch.build_plan("a5", "T-1", ev, prompt="x", stream_json=False).argv
    assert "--output-format" not in plain and plain[-2] == "--" and plain[-1].endswith("\nx")


def test_cli_launch_print_keeps_text_output(tmp_path, capsys):
    rc = cli.main(["launch", "a5", "--ticket", "T-1", "--events", str(tmp_path / "e.jsonl"),
                   "-p", "x", "--dry-run"])
    assert rc == 0 and "--output-format" not in json.loads(capsys.readouterr().out)["argv"]


# --------------------------------------------------------------- run_agent
FAKE_CLAUDE = """
import sys, time
for line in open(sys.argv[1], encoding="utf-8"):
    sys.stdout.write(line)
sys.stdout.flush()
print("dòng không phải json")
print("lỗi trên stderr", file=sys.stderr, flush=True)
for i in range(int(sys.argv[2])):
    print('{"type":"stream_event","i":%d}' % i)
sys.exit(int(sys.argv[3]))
"""


def run_fake(tmp_path: Path, rc: int = 0, extra_lines: int = 0,
             env: dict | None = None) -> tuple[int, str]:
    """Chạy run-agent như RunStore.start: stdout+stderr vào .log, cmd có stream-json."""
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    exit_file, log = tmp_path / "run.exit", tmp_path / "run.log"
    cmd = [sys.executable, "-m", "agents_office", "run-agent", str(exit_file), "--",
           sys.executable, str(script), str(FIXTURE), str(extra_lines), str(rc),
           "--output-format", "stream-json"]
    with open(log, "wb") as f:
        code = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT,
                              env={**os.environ, **(env or {})},
                              timeout=60).returncode
    assert exit_file.read_text() == str(code)
    return code, log.read_text(encoding="utf-8")


def test_run_agent_stream_json_writes_usage_and_readable_log(tmp_path):
    code, log = run_fake(tmp_path, rc=3)
    assert code == 3
    s = usage.load()
    assert s.five_hour == UsageWindow(43.0, RESET_5H)  # sự kiện sau thắng
    assert s.seven_day == UsageWindow(25.0, RESET_WEEK)
    assert '"type"' not in log  # không ghi JSON thô
    for want in ("[phiên] model=claude-opus-5-5", "Đang đọc code.", "→ Read", "src/x.py",
                 "✗ lỗi tool: File does not exist.", "[usage] allowed · 5h 42% · tuần 17%",
                 "[usage] allowed_warning · 5h 43% · tuần 25%", "[kết thúc] success",
                 "dòng không phải json", "lỗi trên stderr"):
        assert want in log, want


def test_run_agent_log_is_utf8_under_ascii_locale(tmp_path):
    # claude giả cũng chạy dưới locale này: backslashreplace để nó không chết (JSON vẫn hợp lệ)
    env = {"PYTHONIOENCODING": "ascii:backslashreplace", "LC_ALL": "C", "LANG": "C",
           "PYTHONUTF8": "0"}
    code, log = run_fake(tmp_path, env=env)
    assert code == 0 and "Đang đọc code." in log and "[usage] allowed · 5h 42%" in log


def test_run_agent_stream_json_many_lines_no_deadlock(tmp_path):
    code, _ = run_fake(tmp_path, extra_lines=50_000)
    assert code == 0 and usage.load() is not None


def test_run_agent_usage_write_failure_does_not_break_run(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv(usage.ENV_USAGE, str(blocker / "sub" / "usage.json"))
    code, log = run_fake(tmp_path, rc=0)
    assert code == 0 and "[kết thúc] success" in log


def test_run_agent_without_stream_json_unchanged(tmp_path, capfd):
    exit_file = tmp_path / "x.exit"
    rc = dispatch.run_agent([str(exit_file), "--", sys.executable, "-c",
                             "print('{\"type\": \"rate_limit_event\"}')"])
    assert rc == 0 and '{"type": "rate_limit_event"}' in capfd.readouterr().out


def test_format_stream_event_ignores_unknown():
    assert dispatch.format_stream_event({"type": "stream_event"}) is None
    assert dispatch.format_stream_event({"type": "assistant", "message": None}) is None
    assert dispatch.format_stream_event({"type": "user", "message": {"content": "x"}}) is None


# ------------------------------------------------------- usage --install-statusline
def settings_file() -> Path:
    return usage.claude_settings_path()


def install(capsys, *extra) -> tuple[int, str, str]:
    rc = cli.main(["usage", "--install-statusline", *extra])
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_install_into_missing_settings(capsys, tmp_path):
    assert settings_file() == tmp_path / "claude" / "settings.json"  # conftest
    rc, out, _ = install(capsys)
    assert rc == 0 and "đã gắn" in out
    line = json.loads(settings_file().read_text())["statusLine"]
    assert line == {"type": "command", "command": usage.statusline_command()}
    assert line["command"].endswith("-m agents_office statusline")
    rc, out, _ = install(capsys)  # chạy lại: không đổi gì
    assert rc == 0 and "sẵn" in out


def test_install_keeps_other_keys_and_empty_file(capsys):
    f = settings_file()
    f.parent.mkdir(parents=True)
    f.write_text("")
    assert install(capsys)[0] == 0
    f.write_text(json.dumps({"model": "opus", "hooks": {"Stop": []}}))
    assert install(capsys)[0] == 0
    data = json.loads(f.read_text())
    assert data["model"] == "opus" and data["hooks"] == {"Stop": []} and "statusLine" in data
    assert [p.name for p in f.parent.iterdir()] == ["settings.json"]  # không sót file tạm


def test_install_does_not_override_other_statusline(capsys):
    f = settings_file()
    f.parent.mkdir(parents=True)
    other = {"statusLine": {"type": "command", "command": "~/my-line.sh"}, "x": 1}
    f.write_text(json.dumps(other))
    rc, _, err = install(capsys)
    assert rc == 1 and "--force" in err and "my-line.sh" in err
    assert json.loads(f.read_text()) == other
    rc, _, _ = install(capsys, "--force")
    data = json.loads(f.read_text())
    assert rc == 0 and data["x"] == 1 and data["statusLine"]["command"] == usage.statusline_command()


@pytest.mark.parametrize("body", ["{hỏng", "[1, 2]", '"chuỗi"'])
def test_install_broken_settings_untouched(capsys, body):
    f = settings_file()
    f.parent.mkdir(parents=True)
    f.write_text(body)
    rc, _, err = install(capsys, "--force")
    assert rc == 1 and "lỗi" in err and f.read_text() == body


def test_cli_usage_shows_snapshot(capsys):
    assert cli.main(["usage"]) == 0
    assert "Chưa có dữ liệu" in capsys.readouterr().out
    usage.save(UsageSnapshot(UsageWindow(42, RESET_5H), None, datetime.now(timezone.utc)))
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "5h    42%" in out and "Tuần  —" in out and str(usage.usage_path()) in out


def test_usage_empty_is_two_short_lines():
    lines = USAGE_EMPTY.splitlines()
    assert len(lines) == 2 and all(len(line) <= 40 for line in lines)
    assert "agents-office usage --install-statusline" in USAGE_EMPTY
