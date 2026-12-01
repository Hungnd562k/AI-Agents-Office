"""Test UI qua Textual pilot, với nguồn dữ liệu được tiêm vào app."""

from __future__ import annotations

from textual.widgets import DataTable

from agents_office.app import AgentsOfficeApp
from agents_office.simulator import SimulatedOffice
from agents_office.widgets import QuestionScreen


def office_with_question() -> tuple[SimulatedOffice, str]:
    office = SimulatedOffice(seed=7)
    office.rng.random = lambda: 0.0  # type: ignore[method-assign]  # luôn hỏi
    for _ in range(200):
        office.tick()
        if office.open_questions():
            return office, office.open_questions()[0].id
    raise AssertionError("giả lập không phát sinh câu hỏi")


def paused_app(office: SimulatedOffice) -> AgentsOfficeApp:
    app = AgentsOfficeApp(office)
    app.office_screen.paused = True  # không để timer giả lập chạy chen vào test
    return app


async def test_app_renders_injected_office():
    office = SimulatedOffice(seed=1)
    app = paused_app(office)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.office is office
        table = app.screen.query_one("#tickets", DataTable)
        assert table.row_count == len(office.tickets)


async def test_answer_question_through_modal():
    office, qid = office_with_question()
    q = office.question(qid)
    app = paused_app(office)
    async with app.run_test() as pilot:
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, QuestionScreen)
        assert app.screen.q is q

        await pilot.press("1")
        await pilot.pause()
        assert not isinstance(app.screen, QuestionScreen)
        assert q.answer == q.tpl.options[0]
        assert app.office_screen.focus_target == ("ticket", q.ticket)


async def test_escape_postpones_question():
    office, qid = office_with_question()
    app = paused_app(office)
    async with app.run_test() as pilot:
        await pilot.press("question_mark")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, QuestionScreen)
        assert office.question(qid).answer is None


async def test_new_ticket_from_input():
    office = SimulatedOffice(seed=1)
    app = paused_app(office)
    async with app.run_test() as pilot:
        before = len(office.tickets)
        await pilot.press("n")
        await pilot.press(*"Fix login")
        await pilot.press("enter")
        await pilot.pause()
        assert len(office.tickets) == before + 1
        assert office.tickets[-1].title == "Fix login"
