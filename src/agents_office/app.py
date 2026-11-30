"""AI Agents Office — TUI shell."""

from __future__ import annotations

from datetime import datetime

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Footer, Header, Input, RichLog

from agents_office.models import Agent
from agents_office.roster import ROOMS, STAGES
from agents_office.simulator import Office
from agents_office.widgets import AgentDetail, Desk, PipelineBar, Room

SPEEDS = [3.0, 1.5, 0.8, 0.4]
STATE_LABEL = {
    "active": "[green3]đang làm[/]",
    "waiting": "[yellow3]chờ người[/]",
    "blocked": "[red3]BLOCKED[/]",
    "done": "[deep_sky_blue1]xong[/]",
}


class AgentsOfficeApp(App):
    TITLE = "AI Agents Office"
    CSS_PATH = "office.tcss"
    BINDINGS = [
        Binding("space", "toggle_pause", "Tạm dừng/Chạy"),
        Binding("n", "new_ticket", "Ticket mới"),
        Binding("plus,equals_sign", "speed(1)", "Nhanh"),
        Binding("minus", "speed(-1)", "Chậm"),
        Binding("escape", "close_cmd", "Đóng", show=False),
        Binding("q", "quit", "Thoát"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.office = Office()
        self.selected: Agent | None = None
        self.paused = False
        self.speed_idx = 1
        self._sim_timer = None

    # ----------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield PipelineBar(id="pipeline")
        with Horizontal(id="main"):
            with VerticalScroll(id="floor"):
                for room in ROOMS:
                    yield Room(room, [a for a in self.office.agents if a.room == room])
            with Vertical(id="side"):
                yield AgentDetail(id="detail")
                yield DataTable(id="tickets", cursor_type="row", zebra_stripes=True)
                yield RichLog(id="log", markup=True, wrap=True, min_width=20)
        yield Input(placeholder="Tiêu đề ticket mới… (Enter tạo, Esc hủy)", id="cmd")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#detail").border_title = "Nhân viên"
        self.query_one("#tickets").border_title = "Ticket"
        self.query_one("#log").border_title = "Hoạt động"
        table = self.query_one(DataTable)
        table.add_columns("Ticket", "Stage", "Trạng thái", "Phạm vi", "QC✗")
        self.query_one(AgentDetail).show(None)
        self._log("Văn phòng mở cửa. [grey50](dữ liệu giả lập)[/]")
        self.set_interval(0.5, self._tick_frames)
        self._restart_sim_timer()
        self._refresh_all()
        self.query(Desk).first().focus()

    # ------------------------------------------------------------- simulation
    def _restart_sim_timer(self) -> None:
        if self._sim_timer:
            self._sim_timer.stop()
        self._sim_timer = self.set_interval(SPEEDS[self.speed_idx], self._step)
        self.sub_title = self._subtitle()

    def _subtitle(self) -> str:
        state = "⏸ tạm dừng" if self.paused else f"▶ x{self.speed_idx + 1}"
        return f"workflow CD_NOVA_AI · {state}"

    def _step(self) -> None:
        if self.paused:
            return
        for line in self.office.tick():
            self._log(line)
        self._refresh_all()

    def _tick_frames(self) -> None:
        for desk in self.query(Desk):
            desk.animate_frame()

    def _refresh_all(self) -> None:
        self.query_one(PipelineBar).show(self.office.tickets)
        table = self.query_one(DataTable)
        cursor = table.cursor_row
        table.clear()
        for t in reversed(self.office.tickets):
            stage = "—" if t.state == "done" else STAGES[t.stage].label
            table.add_row(t.key, stage, STATE_LABEL[t.state],
                          "+".join(s.upper() for s in t.scope),
                          str(t.qc_fails or ""), key=t.key)
        if table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))
        self.query_one(AgentDetail).show(self.selected)

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.query_one(RichLog).write(f"[grey50]{ts}[/] {msg}")

    # ----------------------------------------------------------------- events
    def on_desk_selected(self, event: Desk.Selected) -> None:
        self.selected = event.agent
        self.query_one(AgentDetail).show(event.agent)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        title = event.value.strip()
        if title:
            t = self.office.new_ticket(title)
            self._log(f"[b]{t.key}[/] mới: {title}")
            self._refresh_all()
        self.action_close_cmd()

    # ---------------------------------------------------------------- actions
    def action_toggle_pause(self) -> None:
        self.paused = not self.paused
        self.sub_title = self._subtitle()

    def action_speed(self, delta: int) -> None:
        self.speed_idx = max(0, min(len(SPEEDS) - 1, self.speed_idx + delta))
        self._restart_sim_timer()

    def action_new_ticket(self) -> None:
        cmd = self.query_one("#cmd", Input)
        cmd.add_class("visible")
        cmd.value = ""
        cmd.focus()

    def action_close_cmd(self) -> None:
        cmd = self.query_one("#cmd", Input)
        if cmd.has_class("visible"):
            cmd.remove_class("visible")
            if self.selected:
                self.query_one(f"#desk-{self.selected.id}").focus()


def main() -> None:
    AgentsOfficeApp().run()


if __name__ == "__main__":
    main()
