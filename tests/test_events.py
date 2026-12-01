"""Test event log: ghi/đọc, dựng trạng thái, kênh trả lời ngược cho agent, CLI."""

from __future__ import annotations

import json
import threading
import time

import pytest

from agents_office import cli, events
from agents_office.app import AgentsOfficeApp
from agents_office.events import EventLogOffice, append_event
from agents_office.models import Status
from agents_office.roster import STAGES, build_roster
from agents_office.source import OfficeSource
from agents_office.widgets import QuestionScreen

ROSTER = build_roster()
ANALYST = next(a.id for a in ROSTER if a.role.key == "analyst")
BE = next(a.id for a in ROSTER if a.role.key == "be")


@pytest.fixture
def log(tmp_path):
    return tmp_path / "events.jsonl"


def ask(log, qid="Q-1", ticket="T-1", agent=ANALYST, topic="fee", blocking=False, **kw):
    append_event(log, "question_asked", by=agent, question=qid, ticket=ticket, agent=agent,
                 topic=topic, location="FeeService.cs:142", snippet="if (term > 12)",
                 issue="> hay >= ?", options=["giữ >", "đổi >="], suggested=1,
                 blocking=blocking, **kw)


def seed(log):
    append_event(log, "ticket_created", ticket="T-1", title="Sửa phí", scope=["be"])
    append_event(log, "stage_started", ticket="T-1", stage="analyze", assignees=[ANALYST])


# ------------------------------------------------------------------- ghi
def test_append_rejects_unknown_type_and_missing_fields(log):
    with pytest.raises(ValueError, match="không hỗ trợ"):
        append_event(log, "nope")
    with pytest.raises(ValueError, match="title"):
        append_event(log, "ticket_created", ticket="T-1")
    assert not log.exists()


def test_append_writes_one_versioned_json_line(log):
    append_event(log, "log", by="a1", message="xin chào")
    (line,) = log.read_text().splitlines()
    event = json.loads(line)
    assert event["v"] == events.VERSION and event["type"] == "log"
    assert event["by"] == "a1" and event["message"] == "xin chào" and event["ts"]


def test_concurrent_writers_do_not_interleave(log):
    def writer(n):
        for i in range(50):
            append_event(log, "log", by=f"w{n}", message="x" * 2000 + str(i))

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = log.read_text().splitlines()
    assert len(lines) == 200
    assert all(json.loads(line)["type"] == "log" for line in lines)


# ---------------------------------------------------------- dựng trạng thái
def test_office_satisfies_protocol(log):
    assert isinstance(EventLogOffice(log), OfficeSource)


def test_missing_file_is_empty_office(log):
    office = EventLogOffice(log)
    assert office.tickets == [] and office.tick() == []


def test_replay_builds_ticket_agents_and_question(log):
    seed(log)
    ask(log, blocking=True)
    office = EventLogOffice(log)

    t = office.ticket("T-1")
    assert (t.title, t.scope, STAGES[t.stage].key, t.state) == ("Sửa phí", ("be",), "analyze", "active")
    assert t.assignees == [ANALYST]

    q = office.question("Q-1")
    assert q.blocking and q.tpl.options == ("giữ >", "đổi >=") and q.tpl.suggested == 1
    a = office.agent(ANALYST)
    assert a.status is Status.ASKING and a.question == "Q-1"
    assert [x.id for x in office.drain_new_questions()] == ["Q-1"]
    assert office.drain_new_questions() == []


def test_tick_reads_only_new_events(log):
    seed(log)
    office = EventLogOffice(log)
    first = office.tick()  # log của lần replay
    assert any("T-1" in line for line in first)
    assert office.tick() == []

    ask(log)
    lines = office.tick()
    assert len(lines) == 1 and "Q-1" in lines[0]
    assert office.open_questions()[0].id == "Q-1"


def test_partial_line_waits_until_complete(log):
    seed(log)
    office = EventLogOffice(log)
    office.tick()
    raw = json.dumps({"v": 1, "type": "log", "message": "xong"}) + "\n"
    with open(log, "a") as f:
        f.write(raw[:10])
    assert office.tick() == []
    with open(log, "a") as f:
        f.write(raw[10:])
    assert office.tick() == ["xong"]


def test_bad_events_are_reported_not_fatal(log):
    seed(log)
    with open(log, "a") as f:
        f.write("không phải json\n")
        f.write(json.dumps({"type": "teleport"}) + "\n")
        f.write(json.dumps({"type": "stage_started", "ticket": "NOPE", "stage": "qc"}) + "\n")
        f.write(json.dumps({"type": "agent_status", "agent": ANALYST, "status": "dancing"}) + "\n")
        f.write(json.dumps({"v": 99, "type": "log", "message": "tương lai"}) + "\n")
    office = EventLogOffice(log)
    warnings = [line for line in office.tick() if "⚠" in line]
    assert len(warnings) == 5
    assert office.ticket("T-1").state == "active"


def test_answer_writes_event_and_resumes_agent(log):
    seed(log)
    ask(log)
    office = EventLogOffice(log)
    line = office.answer("Q-1", "đổi >=")

    assert "Q-1" in line
    q = office.question("Q-1")
    assert q.answer == "đổi >=" and q in office.ticket("T-1").decisions()
    a = office.agent(ANALYST)
    assert a.status is Status.WORKING and a.question is None
    last = json.loads(log.read_text().splitlines()[-1])
    assert last["type"] == "question_answered" and last["by"] == "director"

    reopened = EventLogOffice(log)  # trạng thái sống sót qua lần mở lại
    assert reopened.question("Q-1").answer == "đổi >="
    assert reopened.drain_new_questions() == []


def test_answering_twice_is_ignored(log):
    seed(log)
    ask(log)
    append_event(log, "question_answered", question="Q-1", answer="một")
    append_event(log, "question_answered", question="Q-1", answer="hai")
    office = EventLogOffice(log)
    assert office.question("Q-1").answer == "một"


def test_stage_flow_qc_and_done(log):
    seed(log)
    append_event(log, "stage_finished", ticket="T-1")
    append_event(log, "stage_started", ticket="T-1", stage="qc", assignees=[BE])
    append_event(log, "qc_result", ticket="T-1", result="FAIL")
    append_event(log, "stage_started", ticket="T-1", stage="cleanup", assignees=[BE])
    append_event(log, "stage_finished", ticket="T-1")
    office = EventLogOffice(log)
    t = office.ticket("T-1")
    assert t.qc_fails == 1 and t.state == "done" and t.assignees == []
    assert office.agent(ANALYST).status is Status.DONE
    office.tick()
    office.tick()
    assert office.agent(ANALYST).status is Status.IDLE  # hết cooldown


def test_closing_stage_with_open_question_warns(log):
    seed(log)
    ask(log)
    append_event(log, "stage_finished", ticket="T-1")
    office = EventLogOffice(log)
    assert any("câu hỏi mở" in line for line in office.tick())


def test_ticket_blocked(log):
    seed(log)
    append_event(log, "ticket_blocked", ticket="T-1", reason="QC FAIL 3 lần")
    office = EventLogOffice(log)
    assert office.ticket("T-1").state == "blocked"
    assert office.agent(ANALYST).status is Status.BLOCKED


def test_new_ticket_from_director(log):
    office = EventLogOffice(log)
    t = office.new_ticket("Fix login")
    assert t.key.startswith("DIR-") and t.title == "Fix login"
    assert EventLogOffice(log).ticket(t.key).title == "Fix login"


def test_untrusted_text_is_escaped_in_log(log):
    append_event(log, "ticket_created", ticket="T-[b]", title="[red]bẫy[/red]")
    lines = EventLogOffice(log).tick()
    assert "\\[red]" in lines[0]


# ------------------------------------------------------------------ CLI
def ask_argv(log, *extra):
    return ["ask", "--events", str(log), "--ticket", "T-1", "--agent", BE, "--topic", "fee",
            "--location", "Fee.cs:1", "--issue", "> hay >=?", "-o", "giữ", "-o", "đổi", *extra]


def test_cli_emit(log, capsys):
    assert cli.main(["emit", "--events", str(log), "ticket_created", "ticket=T-9",
                     "title=Một ticket", 'scope=["be","fe"]']) == 0
    assert EventLogOffice(log).ticket("T-9").scope == ("be", "fe")
    assert cli.main(["emit", "--events", str(log), "ticket_created", "ticket=T-8"]) == 1
    assert "title" in capsys.readouterr().err


def test_cli_ask_waits_for_answer(log, capsys):
    seed(log)

    def director():
        for _ in range(100):
            office = EventLogOffice(log)
            if office.open_questions():
                office.answer(office.open_questions()[0].id, "đổi")
                return
            time.sleep(0.05)

    threading.Thread(target=director).start()
    assert cli.main(ask_argv(log, "--id", "Q-7", "--timeout", "5")) == 0
    assert capsys.readouterr().out.strip() == "đổi"


def test_cli_ask_times_out(log, capsys):
    seed(log)
    assert cli.main(ask_argv(log, "--timeout", "0.2")) == cli.EXIT_TIMEOUT
    assert EventLogOffice(log).open_questions()


def test_cli_ask_reuses_decision(log, capsys):
    seed(log)
    ask(log, topic="fee")
    append_event(log, "question_answered", question="Q-1", answer="đổi >=")
    assert cli.main(ask_argv(log, "--timeout", "0.2")) == 0
    assert capsys.readouterr().out.strip() == "đổi >="
    office = EventLogOffice(log)
    assert len(office.ticket("T-1").questions) == 1
    assert ("be", "fee") in office.ticket("T-1").handled_topics


def test_cli_answer(log):
    seed(log)
    ask(log)
    assert cli.main(["answer", "--events", str(log), "Q-1", "giữ"]) == 0
    assert EventLogOffice(log).question("Q-1").answer == "giữ"


# ------------------------------------------------------------------- UI
async def test_ui_answer_goes_into_event_log(log):
    seed(log)
    ask(log)
    app = AgentsOfficeApp(EventLogOffice(log))
    app.office_screen.paused = True
    async with app.run_test() as pilot:
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, QuestionScreen)
        await pilot.press("2")
        await pilot.pause()
    last = json.loads(log.read_text().splitlines()[-1])
    assert (last["type"], last["question"], last["answer"]) == ("question_answered", "Q-1", "đổi >=")
