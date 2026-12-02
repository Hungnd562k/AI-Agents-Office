"""Số liệu hiệu quả phiên: đọc transcript, nối phiên với agent/ticket, gom theo office/tòa nhà."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agents_office import cli, events, hooks, metrics
from agents_office.building import OfficeEntry


def _a(mid, ts, inp=0, cr=0, cw=0, out=0, tools=(), model="claude-opus-5-5", **extra):
    return {"type": "assistant", "timestamp": ts, **extra,
            "message": {"id": mid, "model": model,
                        "usage": {"input_tokens": inp, "cache_read_input_tokens": cr,
                                  "cache_creation_input_tokens": cw, "output_tokens": out},
                        "content": [{"type": "tool_use", "id": t, "name": "Bash", "input": {}}
                                    for t in tools]}}


def _u(ts, content, **extra):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": content}, **extra}


def _err(tid, text):
    return {"type": "tool_result", "tool_use_id": tid, "is_error": True, "content": text}


TRANSCRIPT = [
    {"type": "mode", "mode": "normal"},
    _u("2026-12-01T09:00:00Z", "Bạn được giao bước build"),
    _a("m1", "2026-12-01T09:00:05Z", inp=2, cw=19000, out=100, tools=["t1"]),
    _a("m1", "2026-12-01T09:00:05Z", inp=2, cw=19000, out=100, tools=["t2"]),  # cùng message
    _u("2026-12-01T09:00:06Z", [_err("t1", "This command requires approval"),
                                _err("t2", "exit code 1")]),
    _u("2026-12-01T09:00:06Z", "<system-reminder>", isMeta=True),
    _a("m2", "2026-12-01T09:02:00Z", inp=1, cr=19000, cw=500, out=300, tools=["t3"]),
    _u("2026-12-01T09:02:01Z", [{"type": "tool_result", "tool_use_id": "t3", "content": "ok"}]),
    _a("m3", "2026-12-01T09:05:00Z", inp=1, cr=19500, out=50),
    {"type": "cost-state", "totalCostUSD": 0.5, "totalAPIDuration": 60000,
     "totalToolDuration": 2000, "totalLinesAdded": 40, "totalLinesRemoved": 3},
]


def write_jsonl(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


@pytest.fixture
def claude_home(tmp_path, monkeypatch):
    home = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def test_parse_transcript(tmp_path):
    p = write_jsonl(tmp_path / "s.jsonl", TRANSCRIPT)
    write_jsonl(tmp_path / "s" / "subagents" / "agent-1.jsonl",
                [_a("x1", "2026-12-01T09:03:00Z", inp=5, out=7, model="claude-haiku-5-5",
                    isSidechain=True)])
    m = metrics.parse_transcript(p)
    assert (m.api_calls, m.prompts, m.tool_calls, m.tool_errors, m.denied) == (4, 1, 3, 2, 1)
    assert (m.input_tokens, m.cache_read, m.cache_write, m.output_tokens) == (9, 38500, 19500, 457)
    assert m.startup_context == 19002 and m.peak_context == 19501
    assert (m.cost_usd, m.api_ms, m.lines_added, m.lines_removed) == (0.5, 60000, 40, 3)
    assert m.wall_s == 300 and m.models == {"claude-opus-5-5": 3, "claude-haiku-5-5": 1}
    assert m.denied_cmds == {"Bash": 1}
    assert metrics.parse_transcript(tmp_path / "missing.jsonl") is None


def test_transcript_without_cost_state_has_unknown_cost(tmp_path):
    m = metrics.parse_transcript(write_jsonl(tmp_path / "s.jsonl", TRANSCRIPT[:-1]))
    assert m.cost_usd is None and m.api_calls == 3


def test_denied_key():
    assert metrics.denied_key("Bash", {"command": "X=1 Y=2 python3 - <<EOF"}) == "Bash(python3)"
    assert metrics.denied_key("Bash", {"command": "ps -eo pid"}) == "Bash(ps)"
    assert metrics.denied_key("WebFetch", {"url": "x"}) == "WebFetch"


def test_project_slug():
    assert metrics.project_slug("/home/u/.local/share/x_y") == "-home-u--local-share-x-y"


def test_hook_links_session(tmp_path):
    log = tmp_path / ".office" / "events.jsonl"
    env = {hooks.ENV_AGENT: "dev1", hooks.ENV_TICKET: "T-1", hooks.ENV_STAGE: "build",
           events.ENV_PATH: str(log)}
    payload = {"hook_event_name": "SessionStart", "session_id": "abc",
               "transcript_path": "/x/abc.jsonl", "cwd": "/w"}
    assert hooks.run(io.StringIO(json.dumps(payload)), env=env) == 0
    rows = [json.loads(l) for l in log.read_text().splitlines()]
    link = next(r for r in rows if r["type"] == "session")
    assert {k: link[k] for k in ("agent", "session", "ticket", "stage", "transcript", "cwd",
                                 "phase")} == {"agent": "dev1", "session": "abc", "ticket": "T-1",
                                               "stage": "build", "transcript": "/x/abc.jsonl",
                                               "cwd": "/w", "phase": "start"}
    # office đọc event session không báo ⚠ (agent_status của dev1 thì có, vì đội hình mặc định)
    only = write_jsonl(tmp_path / "only.jsonl", [link])
    assert events.EventLogOffice(only).tick() == []


def make_office(root: Path, claude_home: Path) -> OfficeEntry:
    log = root / ".office" / "events.jsonl"
    wt = root / "wt"
    t1 = write_jsonl(claude_home / "projects" / metrics.project_slug(root) / "s1.jsonl", TRANSCRIPT)
    # phiên của bộ điều phối chạy trước khi có event session: dò theo cwd + giờ bắt đầu
    write_jsonl(claude_home / "projects" / metrics.project_slug(wt) / "s2.jsonl", TRANSCRIPT)
    write_jsonl(claude_home / "projects" / metrics.project_slug(wt) / "old.jsonl",
                [_u("2026-11-01T00:00:00Z", "x")])
    started = metrics._ts("2026-12-01T09:00:00Z").isoformat(timespec="seconds")
    run = root / ".office" / "runs" / "T-2" / "test-1-qa.json"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"ticket": "T-2", "stage": "test", "attempt": 1, "agent": "qa",
                               "pid": 1, "cwd": str(wt), "started": started}))
    write_jsonl(log, [
        {"v": 1, "type": "ticket_created", "ticket": "T-1", "title": "a"},
        {"v": 1, "type": "ticket_created", "ticket": "T-2", "title": "b"},
        {"v": 1, "type": "session", "agent": "dev1", "session": "s1", "ticket": "T-1",
         "stage": "build", "transcript": str(t1)},
        {"v": 1, "type": "session", "agent": "dev1", "session": "s1", "phase": "end"},
        {"v": 1, "type": "qc_result", "ticket": "T-1", "result": "FAIL"},
        {"v": 1, "type": "qc_result", "ticket": "T-1", "result": "PASS"},
        {"v": 1, "type": "qc_result", "ticket": "T-2", "result": "PASS"},
        {"v": 1, "type": "ticket_returned", "ticket": "T-1", "stage": "build"},
        {"v": 1, "type": "ticket_done", "ticket": "T-1"},
    ])
    return OfficeEntry(key="o1", name="Office 1", path=root)


def test_collect_links_hook_sessions_and_runs(tmp_path, claude_home):
    entry = make_office(tmp_path / "proj", claude_home)
    records, out = metrics.collect(entry)
    by = {r.session: r for r in records}
    assert set(by) == {"s1", "s2"}
    assert (by["s1"].agent, by["s1"].ticket, by["s1"].stage, by["s1"].source) == \
        ("dev1", "T-1", "build", "hook")
    assert (by["s2"].agent, by["s2"].ticket, by["s2"].stage, by["s2"].source) == \
        ("qa", "T-2", "test", "run")
    assert (out.tickets, out.done, out.qc_tickets, out.qc_first_pass, out.returned) == (2, 1, 2, 1, 1)
    s = metrics.Summary("x")
    for r in records:
        s.add(r)
    s.outcomes = out
    assert s.cost_usd == 1.0 and s.cost_per_session == 0.5 and s.cost_per_done == 1.0
    assert s.tool_error_rate == pytest.approx(2 / 3) and s.denied == 2
    assert s.cache_hit == pytest.approx(38500 / (4 + 38500 + 19500))
    assert [g.key for g in metrics.summarize(records, "agent")] == ["dev1", "qa"]
    assert [g.key for g in metrics.summarize(records, "day")] == [
        metrics._ts("2026-12-01T09:00:00Z").strftime("%Y-%m-%d")]


def test_cli_metrics_per_office_and_global(tmp_path, claude_home, capsys):
    a = make_office(tmp_path / "a", claude_home)
    b = make_office(tmp_path / "b", claude_home)
    building = tmp_path / "building.toml"
    building.write_text(f'name = "T"\n[[offices]]\nkey = "a"\npath = "{a.path}"\n'
                        f'[[offices]]\nkey = "b"\npath = "{b.path}"\n')
    assert cli.main(["--building", str(building), "metrics", "--by", "stage"]) == 0
    out = capsys.readouterr().out
    assert "■ a (a)" in out and "■ b (b)" in out and "■ Toàn tòa nhà" in out
    assert "TOÀN TÒA NHÀ" in out and "$2.00" in out and "ticket xong 2/4" in out
    assert cli.main(["--building", str(building), "metrics", "--json", "--office", "b"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert list(data["offices"]) == ["b"] and data["global"]["sessions"] == 2
    assert {g["key"] for g in data["offices"]["b"]["groups"]} == {"dev1", "qa"}
    assert cli.main(["--building", str(building), "metrics", "--office", "zz"]) == 1
