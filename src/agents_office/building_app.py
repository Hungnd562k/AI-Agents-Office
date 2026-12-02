"""Màn hình tòa nhà: mỗi tầng là một office (bộ service + workflow riêng).

Từ sảnh: ↑/↓ chọn tầng, Enter vào phòng, ? trả lời câu hỏi của bất kỳ tầng nào.
Trong phòng: Esc / b quay về tòa nhà.
"""

from __future__ import annotations

import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from rich.markup import escape
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static

from agents_office.app import OfficeScreen
from agents_office.building import Building, BuildingError, OfficeEntry, load_building
from agents_office.dispatch import Dispatcher, DispatchThread
from agents_office.models import Question, Status
from agents_office.roster import RosterError
from agents_office.simulator import SimulatedOffice
from agents_office.source import OfficeSource
from agents_office.tips import random_tip
from agents_office.widgets import ASK_COLOR, QuestionScreen, UsagePanel, badge

POLL_SECONDS = 1.0
BACKLOG = 300
DEMO_PROJECT = ("Phòng mẫu chạy dữ liệu giả lập theo workflow CD_NOVA_AI. Thêm office thật: "
                "agents-office building add PATH --project \"…\"")


@dataclass
class Floor:
    number: int                     # 0 = tầng trệt (phòng mẫu)
    name: str
    project: str
    entry: OfficeEntry | None = None
    office: OfficeSource | None = None
    error: str | None = None
    backlog: deque[str] = field(default_factory=lambda: deque(maxlen=BACKLOG))
    dispatch: DispatchThread | None = None   # bộ điều phối chạy trong TUI này
    dispatch_note: str = ""                  # "" | tự điều phối | ở tiến trình khác
    auto_default: bool = False               # ticket mới mặc định tự điều phối

    @property
    def label(self) -> str:
        return "Tầng trệt" if self.number == 0 else f"Tầng {self.number}"

    @property
    def title(self) -> str:
        return f"{self.label} · {self.name}"


def open_floor(number: int, entry: OfficeEntry) -> Floor:
    floor = Floor(number, entry.name, entry.project, entry=entry)
    try:
        floor.office = entry.open()
    except (BuildingError, RosterError, OSError) as e:
        floor.error = str(e)
        return floor
    floor.backlog.extend(floor.office.tick())   # log replay: để dành cho lúc vào phòng
    floor.office.drain_new_questions()          # câu hỏi cũ đã hiện ở hộp thư, không báo lại
    return floor


def start_dispatch(floor: Floor, on_message=None) -> None:
    """Chạy bộ điều phối của tầng trong một thread; office khác đã giữ khóa thì thôi."""
    e = floor.entry
    if floor.office is None or e is None:
        return
    d = Dispatcher(e.path, e.key, e.events_path, floor.office.roster)
    floor.auto_default = d.config.auto
    if not d.acquire():
        floor.dispatch_note = "điều phối ở tiến trình khác"
        return
    floor.dispatch = DispatchThread(d, on_message=on_message)
    floor.dispatch.start()
    floor.dispatch_note = "⚙ tự điều phối"


def stop_dispatch(floors) -> None:
    for f in floors:
        if f.dispatch:
            f.dispatch.stop()
            f.dispatch.join(timeout=5)
            f.dispatch = None


def demo_floor() -> Floor:
    return Floor(0, "Phòng mẫu (giả lập)", DEMO_PROJECT, office=SimulatedOffice())


# ------------------------------------------------------------------ render
def floor_stats(office: OfficeSource) -> dict[str, int]:
    tickets = office.tickets
    return {
        "active": sum(t.state == "active" for t in tickets),
        "waiting": sum(t.state == "waiting" for t in tickets),
        "blocked": sum(t.state == "blocked" for t in tickets),
        "done": sum(t.state == "done" for t in tickets),
        "questions": len(office.open_questions()),
        "working": sum(a.status in (Status.WORKING, Status.ASKING) for a in office.agents),
        "staff": len(office.agents),
    }


def render_floor(floor: Floor) -> Text:
    t = Text()
    t.append(floor.project or "(chưa mô tả dự án: thêm `project` trong building.toml)",
             style="grey85" if floor.project else "italic grey50")
    t.append("\n")
    if floor.office is None:
        t.append(f"⚠ {floor.error}", style="bold #e04848")
        t.append("\n▢ ▢ ▢ ▢  phòng tối", style="grey35")
        return t
    office = floor.office
    for room in office.roster.rooms:
        for a in office.agents:
            if a.room == room:
                t.append("▣", style=a.status.color)
        t.append(" ")
    s = floor_stats(office)
    t.append(f" {s['working']}/{s['staff']} đang làm", style="grey62")
    t.append("\n")
    t.append(" → ".join(st.label for st in office.roster.stages), style="grey50")
    return t


def floor_subtitle(floor: Floor) -> str:
    if floor.office is None:
        return "[#e04848]không mở được[/]"
    s = floor_stats(floor.office)
    parts = [f"{s['active'] + s['waiting']} ticket mở"]
    if floor.dispatch_note:
        parts.append(f"[#5fafff]{floor.dispatch_note}[/]")
    if s["blocked"]:
        parts.append(f"[#e04848]{s['blocked']} bị chặn[/]")
    if s["questions"]:
        parts.append(f"[b {ASK_COLOR}]❓ {s['questions']}[/]")
    return " · ".join(parts)


def render_floor_detail(floor: Floor) -> Text:
    t = Text()
    t.append(f"{floor.title}\n", style="bold")
    t.append("\nDự án\n", style="bold #00d7d7")
    t.append(floor.project or "(chưa mô tả)", style="grey85")
    if floor.entry:
        e = floor.entry
        t.append("\n\nThư mục   ", style="bold")
        t.append(str(e.path), style="grey70")
        t.append("\nEvent log ", style="bold")
        exists = e.events_path.exists()
        t.append(str(e.events_path), style="grey70" if exists else "grey50")
        if not exists:
            t.append("  (chưa có, sẽ tạo khi agent làm việc)", style="italic grey50")
    if floor.office is None:
        t.append(f"\n\n⚠ {floor.error}", style="bold #e04848")
        return t

    office = floor.office
    roster = office.roster
    t.append("\n\nWorkflow  ", style="bold")
    t.append(f"{roster.name}", style="bold #d7af00")
    t.append(f"  ({roster.source or 'mặc định trong code'})", style="grey50")
    t.append("\n")
    t.append(" → ".join(f"{st.label}[{','.join(st.roles)}]" for st in roster.stages),
             style="grey70")

    s = floor_stats(office)
    t.append("\n\nTicket    ", style="bold")
    t.append(f"{s['active']} đang làm · {s['waiting']} chờ người · ")
    t.append(f"{s['blocked']} bị chặn", style="#e04848" if s["blocked"] else "")
    t.append(f" · {s['done']} xong")
    if s["questions"]:
        t.append(f"\n❓ {s['questions']} câu hỏi chờ giám đốc", style=f"bold {ASK_COLOR}")

    t.append("\n\nNhân sự", style="bold")
    for room in roster.rooms:
        t.append(f"\n▣ {room}", style="bold grey85")
        for a in office.agents:
            if a.room != room:
                continue
            t.append("\n  ")
            t.append_text(badge(a.role.label, a.role.color))
            t.append(f" {a.id:<6} {a.name:<8} ")
            t.append(f"● {a.status.label}", style=a.status.color)
            if a.task:
                t.append(f"  {a.task[:28]}", style="italic grey50")
    if floor.entry:
        first = office.agents[0].id
        t.append("\n\nMở phiên cho một nhân viên\n", style="bold")
        t.append(f"  agents-office launch {first} --office {floor.entry.key}", style="#3fbf3f")
    return t


# ------------------------------------------------------------------ widgets
class FloorView(Static, can_focus=True):
    """Một tầng của tòa nhà."""

    class Enter(Message):
        def __init__(self, floor: Floor) -> None:
            self.floor = floor
            super().__init__()

    class Selected(Message):
        def __init__(self, floor: Floor) -> None:
            self.floor = floor
            super().__init__()

    BINDINGS = [Binding("enter", "enter", "Vào phòng")]

    def __init__(self, floor: Floor) -> None:
        super().__init__(classes="floor", id=f"floor-{floor.number}")
        self.floor = floor

    def on_mount(self) -> None:
        self.border_title = self.floor.title
        self.redraw()

    def redraw(self) -> None:
        self.update(render_floor(self.floor))
        self.border_subtitle = floor_subtitle(self.floor)
        office = self.floor.office
        self.set_class(office is None, "broken")
        self.set_class(bool(office and office.open_questions()), "asking")

    def on_focus(self) -> None:
        self.post_message(self.Selected(self.floor))

    def on_click(self, event) -> None:
        if event.chain >= 2:
            self.action_enter()

    def action_enter(self) -> None:
        self.post_message(self.Enter(self.floor))


def short_path(path: Path | None) -> str:
    if path is None:
        return "chưa có file"
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


class Roof(Static):
    """Mái tòa nhà, rộng bằng thân."""

    def __init__(self, name: str, **kw) -> None:
        super().__init__(**kw)
        self.name_text = name

    def render(self) -> Text:
        w = max(self.size.width, 20)
        sign = f"  {self.name_text.upper()}  "
        t = Text(no_wrap=True)
        t.append(" " * (w // 2) + "▲\n", style="grey62")                  # cột ăng-ten
        t.append(" " * 2 + "▄" * (w - 4) + "\n", style="#d7af00")
        side = max(0, w - len(sign))
        t.append("█" * (side // 2), style="#d7af00")
        t.append(sign, style="bold black on #d7af00")
        t.append("█" * (side - side // 2), style="#d7af00")
        return t


class Lobby(Static):
    """Sảnh tầng trệt: cửa ra vào, chú thích, hướng dẫn phím."""

    def __init__(self, empty: bool, **kw) -> None:
        super().__init__(**kw)
        self.empty = empty

    def render(self) -> Text:
        w = max(self.size.width, 20)
        door = "▐ SẢNH ▌"
        side = max(0, w - len(door))
        t = Text(no_wrap=True)
        t.append("▀" * (side // 2), style="grey50")
        t.append(door, style="bold #d7af00")
        t.append("▀" * (side - side // 2) + "\n", style="grey50")
        t.append("▔" * w + "\n", style="grey35")
        for status in (Status.WORKING, Status.ASKING, Status.WAITING, Status.BLOCKED, Status.IDLE):
            t.append("▣", style=status.color)
            t.append(f" {status.label}  ", style="grey62")
        t.append("\n↑↓ chọn tầng · Enter vào phòng (n giao việc) · ? trả lời · "
                 "a thêm văn phòng · e sửa",
                 style="grey50")
        if self.empty:
            t.append("\nChưa có office nào. Bấm a để thêm văn phòng (hỏi vài câu rồi "
                     "hình thành workflow)", style="italic #d7d700")
        return t


class BuildingScreen(Screen):
    BINDINGS = [
        Binding("up,k", "move(-1)", "Tầng trên", show=False),
        Binding("down,j", "move(1)", "Tầng dưới", show=False),
        Binding("question_mark", "answer_next", "Trả lời câu hỏi"),
        Binding("a", "add_office", "Thêm văn phòng"),
        Binding("e", "edit_office", "Sửa thiết lập"),
        Binding("r", "reload", "Tải lại tòa nhà"),
        Binding("q", "app.quit", "Thoát"),
    ]

    def __init__(self, building: Building, demo: bool | None = None,
                 setup_options: dict | None = None, dispatch: bool = True) -> None:
        super().__init__()
        self.building = building
        self.demo = demo
        self.dispatch = dispatch
        self.setup_options = setup_options or {}  # test: discover_fn, use_claude
        self.floors: list[Floor] = []
        self.selected: Floor | None = None
        self._load_floors()

    def _load_floors(self) -> None:
        self.floors = [open_floor(i + 1, e) for i, e in enumerate(self.building.offices)]
        show_demo = not self.floors if self.demo is None else self.demo
        if show_demo:
            self.floors.insert(0, demo_floor())
        self.title = self.building.name
        self.sub_title = f"{len(self.building.offices)} office · {short_path(self.building.source)}"

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="bmain"):
            with VerticalScroll(id="tower"):
                yield Roof(self.building.name, id="roof")
                for floor in sorted(self.floors, key=lambda f: -f.number):
                    yield FloorView(floor)
                yield Lobby(empty=not self.building.offices, id="lobby")
            with Vertical(id="bside"):
                yield UsagePanel()
                with VerticalScroll(id="floor-detail"):
                    yield Static(id="floor-detail-body")
                yield DataTable(id="inbox", cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.set_interval(POLL_SECONDS, self._poll)
        self._start_dispatch()
        self._setup()
        if tip := random_tip():
            self.app.notify(tip, title="💡 Mẹo", timeout=6)

    def on_unmount(self) -> None:
        stop_dispatch(self.floors)

    def _start_dispatch(self) -> None:
        if not self.dispatch:
            return
        for floor in self.floors:
            start_dispatch(floor, on_message=lambda line, f=floor: self._on_dispatch_line(f, line))

    def _on_dispatch_line(self, floor: Floor, line: str) -> None:
        """Gọi từ thread điều phối: chỉ báo lên màn hình khi có chuyện cần giám đốc."""
        if "BLOCKED" in line or line.startswith("lỗi"):
            try:
                self.app.call_from_thread(self.app.notify, line, title=floor.title,
                                          severity="error", timeout=10)
            except RuntimeError:
                pass

    def _setup(self) -> None:
        """Lấy tham chiếu widget; gọi lại sau mỗi lần recompose."""
        self.detail = self.query_one("#floor-detail", VerticalScroll)
        self.detail_body = self.query_one("#floor-detail-body", Static)
        self.inbox = self.query_one("#inbox", DataTable)
        self.detail.border_title = "Phòng đang chọn"
        self.inbox.border_title = "Hộp thư giám đốc (Enter để trả lời)"
        self.inbox.add_columns("Tầng", "Câu hỏi", "Ai hỏi", "Ticket", "Vấn đề")
        self._refresh()
        views = self.views
        if views:
            views[0].focus()

    @property
    def views(self) -> list[FloorView]:
        return list(self.query(FloorView))

    # ------------------------------------------------------------------ data
    def _in_office(self) -> bool:
        return any(isinstance(s, OfficeScreen) for s in self.app.screen_stack)

    def _poll(self) -> None:
        if self._in_office():
            return  # phòng đang mở tự đọc log của nó; các tầng khác chờ tới lúc về sảnh
        for floor in self.floors:
            if floor.office is None:
                continue
            floor.backlog.extend(floor.office.tick())
            for q in floor.office.drain_new_questions():
                self._alert(floor, q)
        self._refresh()

    def _alert(self, floor: Floor, q: Question) -> None:
        a = floor.office.agent(q.agent_id)
        self.app.notify(f"{a.name} ({a.role.label}) hỏi về {q.ticket}:\n{q.tpl.issue}",
                        title=f"❓ {floor.title}", severity="warning", timeout=8)
        self.app.bell()

    def _questions(self) -> list[tuple[Floor, Question]]:
        return [(f, q) for f in self.floors if f.office for q in f.office.open_questions()]

    def _refresh(self) -> None:
        for view in self.views:
            view.redraw()
        if self.selected:
            self.detail_body.update(render_floor_detail(self.selected))
        else:
            self.detail_body.update("Chọn một tầng để xem phòng đó làm dự án gì")
        table = self.inbox
        keep = table.cursor_row
        table.clear()
        for floor, q in self._questions():
            a = floor.office.agent(q.agent_id)
            table.add_row(floor.label, q.id, f"{a.name}({a.role.label})", q.ticket,
                          escape(q.tpl.issue[:60]), key=f"{floor.number}:{q.id}")
        if table.row_count:
            table.move_cursor(row=min(keep, table.row_count - 1))

    # --------------------------------------------------------------- actions
    def on_floor_view_selected(self, event: FloorView.Selected) -> None:
        self.selected = event.floor
        self.detail_body.update(render_floor_detail(event.floor))

    def on_floor_view_enter(self, event: FloorView.Enter) -> None:
        self.enter_floor(event.floor)

    def enter_floor(self, floor: Floor) -> None:
        if floor.office is None:
            self.app.notify(f"{floor.title}: {floor.error}", severity="error", timeout=6)
            return
        backlog = list(floor.backlog)
        floor.backlog.clear()
        screen = OfficeScreen(floor.office, title=floor.title, can_leave=True, backlog=backlog,
                              can_auto=floor.entry is not None, auto_default=floor.auto_default)
        self.app.push_screen(screen, lambda _: self._back_from(floor))

    def _back_from(self, floor: Floor) -> None:
        self._refresh()
        for view in self.views:
            if view.floor is floor:
                view.focus()

    def action_move(self, delta: int) -> None:
        views = self.views
        if not views:
            return
        current = next((i for i, v in enumerate(views) if v.has_focus), -1)
        views[max(0, min(len(views) - 1, current + delta))].focus()

    def _open_question(self, floor: Floor, q: Question) -> None:
        def done(answer: str | None) -> None:
            if answer and q.answer is None:
                floor.backlog.append(floor.office.answer(q.id, answer))
                self._refresh()

        self.app.push_screen(QuestionScreen(q, floor.office.agent(q.agent_id)), done)

    def action_answer_next(self) -> None:
        pending = self._questions()
        if self.selected:  # ưu tiên tầng đang chọn
            pending.sort(key=lambda fq: fq[0] is not self.selected)
        if pending:
            self._open_question(*pending[0])
        else:
            self.app.notify("Không có câu hỏi nào đang chờ.", timeout=3)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        number, _, qid = str(event.row_key.value).partition(":")
        for floor, q in self._questions():
            if str(floor.number) == number and q.id == qid:
                self._open_question(floor, q)
                return

    async def action_reload(self, focus_key: str | None = None, quiet: bool = False) -> None:
        try:
            self.building = load_building(self.building.source)
        except BuildingError as e:
            self.app.notify(str(e), severity="error", timeout=8)
            return
        self.selected = None
        stop_dispatch(self.floors)
        self._load_floors()
        self._start_dispatch()
        await self.recompose()
        self._setup()
        for view in self.views:
            if focus_key and view.floor.entry and view.floor.entry.key == focus_key:
                view.focus()
        if not quiet:
            self.app.notify(f"Đã tải lại: {len(self.building.offices)} office", timeout=3)

    # ------------------------------------------------------ thiết lập office
    def _open_setup(self, path: Path) -> None:
        from agents_office.setup_screen import SetupScreen

        async def done(result) -> None:
            if result is not None:
                await self.action_reload(focus_key=result.entry.key, quiet=True)

        self.app.push_screen(SetupScreen(path, building=self.building, **self.setup_options),
                             done)

    def action_add_office(self) -> None:
        """Mặc định là thư mục đang đứng khi mở agents-office (sửa được trong form)."""
        self._open_setup(Path(os.getcwd()))

    def action_edit_office(self) -> None:
        if self.selected is None or self.selected.entry is None:
            self.app.notify("Chọn một tầng office thật để sửa thiết lập.", timeout=3)
            return
        self._open_setup(self.selected.entry.path)


class BuildingApp(App):
    TITLE = "AI Agents Office"
    CSS_PATH = ["office.tcss", "building.tcss"]

    def __init__(self, building: Building | None = None, demo: bool | None = None,
                 setup_options: dict | None = None, dispatch: bool = True) -> None:
        super().__init__()
        self.building = building if building is not None else load_building()
        self.building_screen = BuildingScreen(self.building, demo=demo,
                                              setup_options=setup_options, dispatch=dispatch)

    def on_mount(self) -> None:
        self.push_screen(self.building_screen)


def run(path: Path | str | None = None, demo: bool | None = None) -> None:
    BuildingApp(load_building(path), demo=demo).run()
