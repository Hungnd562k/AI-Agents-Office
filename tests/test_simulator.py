"""Test logic cốt lõi của SimulatedOffice.

Xác suất trong simulator đều đi qua `office.rng.random()`; test ghi đè hàm này trên
instance để cố định nhánh (QC pass/fail, có hỏi hay không, câu hỏi có chặn không).
`choice`/`randint` vẫn dùng seed nên chạy lại cho kết quả giống hệt.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from agents_office import simulator
from agents_office.models import Question, Status
from agents_office.questions import QUESTION_BANK
from agents_office.roster import STAGES
from agents_office.simulator import MAX_QC_FAILS, SimulatedOffice
from agents_office.source import OfficeSource

STAGE = {s.key: i for i, s in enumerate(STAGES)}


def make_office(rng_value: float | None = None) -> SimulatedOffice:
    office = SimulatedOffice(seed=7)
    office.tickets.clear()
    if rng_value is not None:
        set_rng(office, rng_value)
    return office


def set_rng(office: SimulatedOffice, value: float) -> None:
    office.rng.random = lambda: value  # type: ignore[method-assign]


def run_until(office: SimulatedOffice, cond: Callable[[], bool], limit: int = 500) -> list[str]:
    log: list[str] = []
    for _ in range(limit):
        if cond():
            return log
        log.extend(office.tick())
    raise AssertionError(f"điều kiện không đạt sau {limit} nhịp")


def start_at(office: SimulatedOffice, stage: str, scope=("be",)):
    t = office.new_ticket("test")
    t.scope = scope
    t.stage = STAGE[stage]
    return t


@pytest.fixture
def no_questions(monkeypatch):
    monkeypatch.setattr(simulator, "ASK_CHANCE", -1.0)


# ------------------------------------------------------------------ interface
def test_simulated_office_satisfies_protocol():
    assert isinstance(SimulatedOffice(seed=1), OfficeSource)


def test_seeded_runs_are_reproducible():
    def trace(seed: int) -> list[str]:
        office = SimulatedOffice(seed=seed)
        out = []
        for _ in range(80):
            out += office.tick()
        return [line for line in out if "⏰" not in line]

    assert trace(3) == trace(3)


# ------------------------------------------------------------------ pipeline
def test_ticket_goes_through_every_stage(no_questions):
    office = make_office(0.99)  # QC luôn PASS
    t = office.new_ticket("test")
    seen = set()

    def done() -> bool:
        seen.add(t.stage)
        return t.state == "done"

    run_until(office, done)
    assert seen == set(range(len(STAGES)))
    assert t.qc_fails == 0
    assert t.assignees == []


def test_staffing_follows_ticket_scope(no_questions):
    office = make_office(0.99)
    t = start_at(office, "build", scope=("be", "fe"))
    office.tick()
    roles = sorted(office.agent(a).role.key for a in t.assignees)
    assert roles == ["be", "fe"]
    assert t.state == "active"


def test_qc_fail_sends_ticket_back_to_build(no_questions):
    office = make_office(0.0)  # QC luôn FAIL
    t = start_at(office, "qc")
    run_until(office, lambda: t.qc_fails == 1)
    assert t.stage == STAGE["build"]
    assert t.state == "waiting"


def test_qc_fail_more_than_twice_blocks_before_release(no_questions):
    office = make_office(0.0)
    t = start_at(office, "qc")
    reached_release = []

    def blocked() -> bool:
        if t.stage == STAGE["release"]:
            reached_release.append(True)
        return t.state == "blocked"

    log = run_until(office, blocked)
    assert t.qc_fails == MAX_QC_FAILS + 1
    assert not reached_release
    assert t.stage == STAGE["qc"]
    assert any("BLOCKED" in line for line in log)

    snapshot = (t.stage, t.progress, t.qc_fails)
    for _ in range(20):
        office.tick()
    assert (t.stage, t.progress, t.qc_fails) == snapshot


# ----------------------------------------------------------------- questions
def test_blocking_question_freezes_ticket_until_answered():
    office = make_office(0.0)  # luôn hỏi, câu hỏi luôn chặn
    t = start_at(office, "analyze")
    run_until(office, lambda: bool(t.open_questions()))

    q = t.open_questions()[0]
    assert q.blocking
    agent = office.agent(q.agent_id)
    assert agent.status is Status.ASKING
    assert agent.question == q.id

    snapshot = (t.stage, t.progress)
    for _ in range(30):
        office.tick()
    assert (t.stage, t.progress) == snapshot

    for pending in t.open_questions():
        office.answer(pending.id, "ok")
    set_rng(office, 0.99)  # không hỏi thêm
    run_until(office, lambda: t.stage != snapshot[0])


def test_non_blocking_question_keeps_stage_open(monkeypatch):
    monkeypatch.setattr(simulator, "ASK_CHANCE", 0.9)
    office = make_office(0.5)  # có hỏi, nhưng không chặn (>= BLOCKING_CHANCE)
    t = start_at(office, "analyze")
    run_until(office, lambda: bool(t.open_questions()))
    assert not any(q.blocking for q in t.open_questions())

    stage = t.stage
    for _ in range(30):
        office.tick()
    assert t.stage == stage
    assert t.progress == t.need - 1  # làm xong phần độc lập rồi đứng chờ

    for q in t.open_questions():
        office.answer(q.id, "ok")
    monkeypatch.setattr(simulator, "ASK_CHANCE", -1.0)
    run_until(office, lambda: t.stage != stage)


def test_stage_never_closes_with_open_questions():
    """Bất biến trên giả lập tự nhiên, nhiều seed, giám đốc trả lời rải rác."""
    for seed in range(5):
        office = SimulatedOffice(seed=seed)
        for n in range(300):
            before = {t.key: (t.stage, bool(t.open_questions())) for t in office.tickets}
            office.tick()
            for t in office.tickets:
                if t.key in before and before[t.key][1]:
                    assert t.stage == before[t.key][0], f"seed={seed} nhịp={n} {t.key}"
            if n % 7 == 0:
                for q in office.open_questions()[:1]:
                    office.answer(q.id, "ok")


def test_answer_resumes_agent_and_records_decision():
    office = make_office(0.0)
    t = start_at(office, "analyze")
    run_until(office, lambda: bool(t.open_questions()))
    q = t.open_questions()[0]
    agent = office.agent(q.agent_id)

    line = office.answer(q.id, "Bug, sửa theo spec")

    assert q.answer == "Bug, sửa theo spec"
    assert q.answered_at is not None
    assert agent.question is None
    assert agent.status is Status.WORKING
    assert agent.task == q.task_before
    assert q in t.decisions()
    assert q.id in line


def test_decision_is_reused_instead_of_asking_again(monkeypatch):
    fee_analyst = next(tpl for tpl in QUESTION_BANK["analyst"] if tpl.topic == "fee_boundary")
    fee_be = next(tpl for tpl in QUESTION_BANK["be"] if tpl.topic == "fee_boundary")
    monkeypatch.setattr(simulator, "QUESTION_BANK", {"be": [fee_be]})

    office = make_office(0.0)
    t = start_at(office, "build", scope=("be",))
    analyst = next(a for a in office.agents if a.role.key == "analyst")
    t.questions.append(Question(
        id="Q-0", ticket=t.key, agent_id=analyst.id, stage="analyze", tpl=fee_analyst,
        blocking=False, asked_at="00:00", answer="Đổi >= theo spec", answered_at="00:01"))

    log = run_until(office, lambda: ("be", "fee_boundary") in t.handled_topics)

    assert len(t.questions) == 1
    assert t.open_questions() == []
    assert office.drain_new_questions() == []
    assert any("dùng lại quyết định Q-0" in line for line in log)


def test_drain_new_questions_returns_each_question_once():
    office = make_office(0.0)
    t = start_at(office, "analyze")
    run_until(office, lambda: bool(t.open_questions()))
    drained = office.drain_new_questions()
    assert [q.id for q in drained] == [q.id for q in t.open_questions()]
    assert office.drain_new_questions() == []
