"""AI Agents Office — màn hình một văn phòng (office) và app chạy riêng một office."""

from __future__ import annotations

from datetime import datetime

from collections.abc import Iterable

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from rich.markup import escape
from textual.widgets import DataTable, Footer, Header, RichLog, Static

from agents_office.models import Question
from agents_office.simulator import SimulatedOffice
from agents_office.source import OfficeSource
from agents_office.widgets import (Desk, NewTicketScreen, PipelineBar, QuestionScreen, Room,
                                   UsagePanel, render_agent, render_ticket)

SPEEDS = [3.0, 1.5, 0.8, 0.4]
STATE_LABEL = {
    "active": "[#3fbf3f]đang làm[/]",
    "waiting": "[#d7d700]chờ người[/]",
    "blocked": "[#e04848]BLOCKED[/]",
    "done": "[#00afff]xong[/]",
}


class OfficeScreen(Screen):
    """Một văn phòng: các phòng, bàn nhân viên, pipeline, ticket, log.

    `can_leave=True` khi mở từ tòa nhà: Esc / b quay về sảnh.
    """

    BINDINGS = [
        Binding("question_mark", "answer_next", "Trả lời câu hỏi"),
        Binding("space", "toggle_pause", "Tạm dừng/Chạy"),
        Binding("n", "new_ticket", "Giao việc"),
        Binding("r", "retry_ticket", "Chạy lại ticket"),
        Binding("plus,equals_sign", "speed(1)", "Nhanh"),
        Binding("minus", "speed(-1)", "Chậm"),
        Binding("escape", "leave", "Về tòa nhà", show=False),
        Binding("b", "leave", "Về tòa nhà"),
        Binding("q", "app.quit", "Thoát"),
    ]

    def __init__(self, office: OfficeSource, *, title: str = "AI Agents Office",
                 can_leave: bool = False, backlog: Iterable[str] = (),
                 can_auto: bool = False, auto_default: bool = False) -> None:
        super().__init__()
        self.can_auto = can_auto  # office thật: ticket mới có thể để bộ điều phối tự chạy
        self.auto_default = auto_default
        self.office = office
        self.title = title
        self.can_leave = can_leave
        self._backlog = list(backlog)  # log tòa nhà đã đọc hộ trước khi vào phòng
        self.focus_target: tuple[str, str] | None = None  # ("agent", id) | ("ticket", key)
        self.paused = False
        self.speed_idx = 1
        self._sim_timer = None

    # ----------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield PipelineBar(id="pipeline")
        with Horizontal(id="main"):
            with VerticalScroll(id="floor"):
                for room in self.office.roster.rooms:
                    yield Room(room, [a for a in self.office.agents if a.room == room])
            with Vertical(id="side"):
                yield UsagePanel()
                with VerticalScroll(id="detail"):
                    yield Static(id="detail-body")
                yield DataTable(id="tickets", cursor_type="row", zebra_stripes=True)
                yield RichLog(id="log", markup=True, wrap=True, min_width=20)
        yield Footer()

    def on_mount(self) -> None:
        self.pipeline = self.query_one(PipelineBar)
        self.detail = self.query_one("#detail", VerticalScroll)
        self.detail_body = self.query_one("#detail-body", Static)
        self.table = self.query_one("#tickets", DataTable)
        self.log_view = self.query_one(RichLog)
        self.desks = list(self.query(Desk))

        self.detail.border_title = "Chi tiết"
        self.table.border_title = "Ticket (chọn để xem quyết định)"
        self.log_view.border_title = "Hoạt động"
        self.table.add_columns("Ticket", "Stage", "Trạng thái", "BE/FE", "QC✗", "❓")
        self._log(f"Văn phòng mở cửa. [grey50]({self.office.description})[/]")
        for line in self._backlog:
            self._log(line)
        self._backlog = []
        self.set_interval(0.5, self._tick_frames)
        self._restart_sim_timer()
        self._refresh_all()
        self.desks[0].focus()

    # ------------------------------------------------------------- simulation
    def _restart_sim_timer(self) -> None:
        if self._sim_timer:
            self._sim_timer.stop()
        self._sim_timer = self.set_interval(SPEEDS[self.speed_idx], self._step)
        self.sub_title = self._subtitle()

    def _subtitle(self) -> str:
        state = "⏸ tạm dừng" if self.paused else f"▶ x{self.speed_idx + 1}"
        return f"đội hình {self.office.roster.name} · {state}"

    def _step(self) -> None:
        if self.paused:
            return
        for line in self.office.tick():
            self._log(line)
        for q in self.office.drain_new_questions():
            self._alert(q)
        self._refresh_all()

    def _alert(self, q: Question) -> None:
        a = self.office.agent(q.agent_id)
        self.app.notify(f"{a.name} ({a.role.label}) hỏi về {q.ticket}:\n{q.tpl.issue}\n"
                    f"Bấm ? để trả lời.", title=f"❓ {q.id} cần giám đốc xác nhận",
                    severity="warning", timeout=8)
        self.app.bell()

    def _tick_frames(self) -> None:
        for desk in self.desks:
            desk.animate_frame()

    def _refresh_all(self) -> None:
        self.pipeline.show(self.office.tickets, self.office.roster.stages)
        table = self.table
        keep = (self.focus_target[1]
                if self.focus_target and self.focus_target[0] == "ticket" else None)
        table.clear()
        for t in reversed(self.office.tickets):
            stage = "—" if t.state == "done" else self.office.roster.stages[t.stage].label
            pending = len(t.open_questions())
            table.add_row(t.key, stage, STATE_LABEL[t.state],
                          "+".join(s.upper() for s in t.scope),
                          str(t.qc_fails or ""),
                          f"[b #ff5fd7]{pending}[/]" if pending else "", key=t.key)
        if keep:
            table.move_cursor(row=table.get_row_index(keep))
        self._show_detail()

    def _name_of(self, agent_id: str) -> str:
        a = self.office.agent(agent_id)
        return f"{a.name}({a.role.label})"

    def _show_detail(self) -> None:
        if self.focus_target is None:
            self.detail_body.update("Chọn một nhân viên (Tab / click) hoặc một ticket")
            return
        kind, ident = self.focus_target
        if kind == "agent":
            a = self.office.agent(ident)
            q = self.office.question(a.question) if a.question else None
            self.detail_body.update(render_agent(a, q))
        else:
            self.detail_body.update(render_ticket(self.office.ticket(ident), self._name_of,
                                                  self.office.roster.stages))

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.write(f"[grey50]{ts}[/] {msg}")

    # ------------------------------------------------------------- questions
    def _open_question(self, q: Question) -> None:
        agent = self.office.agent(q.agent_id)

        def done(answer: str | None) -> None:
            if answer and q.answer is None:
                self._log(self.office.answer(q.id, answer))
                self.focus_target = ("ticket", q.ticket)
                self._refresh_all()

        self.app.push_screen(QuestionScreen(q, agent), done)

    def action_answer_next(self) -> None:
        if self.focus_target and self.focus_target[0] == "agent":
            a = self.office.agent(self.focus_target[1])
            if a.question:
                self._open_question(self.office.question(a.question))
                return
        pending = self.office.open_questions()
        if pending:
            self._open_question(pending[0])
        else:
            self.app.notify("Không có câu hỏi nào đang chờ.", timeout=3)

    # ----------------------------------------------------------------- events
    def on_desk_selected(self, event: Desk.Selected) -> None:
        self.focus_target = ("agent", event.agent.id)
        self._show_detail()

    def on_desk_open_question(self, event: Desk.OpenQuestion) -> None:
        if event.agent.question:
            self._open_question(self.office.question(event.agent.question))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self.table.has_focus and event.row_key.value:
            self.focus_target = ("ticket", event.row_key.value)
            self._show_detail()

    def _create_ticket(self, form: dict | None) -> None:
        if not form:
            return
        t = self.office.new_ticket(form["title"], description=form["description"],
                                   auto=form["auto"], scope=form["scope"])
        how = " · [#5fafff]⚙ tự điều phối[/]" if t.auto else ""
        self._log(f"[b]{t.key}[/] mới: {escape(t.title)}{how}")
        self.focus_target = ("ticket", t.key)
        self._refresh_all()

    # ---------------------------------------------------------------- actions
    def action_toggle_pause(self) -> None:
        self.paused = not self.paused
        self.sub_title = self._subtitle()

    def action_speed(self, delta: int) -> None:
        self.speed_idx = max(0, min(len(SPEEDS) - 1, self.speed_idx + delta))
        self._restart_sim_timer()

    def action_new_ticket(self) -> None:
        roles = {r for st in self.office.roster.stages for r in st.roles}
        scopes = [sc for sc in ("be", "fe") if sc in self.office.roster.roles] \
            if "@scope" in roles else []
        self.app.push_screen(NewTicketScreen(scopes=scopes, auto=self.auto_default,
                                             can_auto=self.can_auto), self._create_ticket)

    def action_leave(self) -> None:
        if self.can_leave:
            self.dismiss()

    def _selected_ticket(self):
        if self.focus_target and self.focus_target[0] == "ticket":
            return self.office.ticket(self.focus_target[1])
        return None

    def action_retry_ticket(self) -> None:
        t = self._selected_ticket()
        if t is None or t.state != "blocked":
            self.app.notify("Chọn một ticket đang BLOCKED trong bảng ticket để chạy lại.",
                            timeout=4)
            return
        self._log(self.office.retry(t.key))
        self._refresh_all()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "retry_ticket":
            return hasattr(self.office, "retry")
        if action == "leave":
            return self.can_leave  # False: ẩn khỏi footer khi chạy riêng một office
        return True


class AgentsOfficeApp(App):
    """Chạy thẳng một office (giả lập hoặc `--events`), không qua tòa nhà."""

    TITLE = "AI Agents Office"
    CSS_PATH = "office.tcss"

    def __init__(self, office: OfficeSource | None = None) -> None:
        super().__init__()
        self.office: OfficeSource = office if office is not None else SimulatedOffice()
        self.office_screen = OfficeScreen(self.office)

    def on_mount(self) -> None:
        self.push_screen(self.office_screen)
