"""Các widget: bàn làm việc, phòng, thanh pipeline, panel chi tiết, hộp câu hỏi."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Group
from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Checkbox, Input, Label, OptionList, Static, Switch, TextArea
from textual.widgets.option_list import Option

from agents_office import usage
from agents_office.models import Agent, Question, Stage, Status, Ticket
from agents_office.usage import UsageSnapshot, UsageWindow

ASK_COLOR = Status.ASKING.color


def split_location(location: str) -> tuple[str, int | None]:
    """"FeeService.cs:142" → ("FeeService.cs", 142); không có số dòng → (…, None)."""
    path, sep, line = location.rpartition(":")
    if sep and path:
        return path, int(line) if line.strip().isdigit() else None
    return location, None


def lexer_for(location: str, snippet: str | None = None) -> str:
    """Tên lexer tô màu code, đoán theo đuôi file trong location."""
    path, _ = split_location(location)
    lexer = Syntax.guess_lexer(path.strip(), snippet)
    return "text" if lexer == "default" else lexer

# Sprite ASCII: (đầu, thân) theo trạng thái, 2 frame cho animation
SPRITES: dict[Status, list[tuple[str, str]]] = {
    Status.WORKING: [(" ( •_•)  ", " ⌐[▤▤]╮ "), (" ( •_•)  ", " ╭[▤▤]¬ ")],
    Status.IDLE: [(" ( -_-) z", "  [__]  "), (" ( -_-) Z", "  [__]  ")],
    Status.WAITING: [(" ( ._.)  ", "  [__]… "), (" ( ._.)  ", "  [__] …")],
    Status.BLOCKED: [(" ( >_<) !", "  [!!]  "), (" ( >_<)  ", "  [!!]  ")],
    Status.DONE: [(" ( ^_^) b", "  [OK]  "), (" ( ^o^) b", "  [OK]  ")],
    Status.ASKING: [(" ( o_o)/?", "  [▤▤]  "), (" ( o_o)/ ", "  [▤▤]  ")],
}


def badge(label: str, color: str) -> Text:
    return Text(f" {label} ", style=f"bold black on {color}")


class Desk(Static, can_focus=True):
    """Một bàn làm việc của agent."""

    BINDINGS = [Binding("enter", "open_question", "Mở câu hỏi", show=False)]

    class Selected(Message):
        def __init__(self, agent: Agent) -> None:
            self.agent = agent
            super().__init__()

    class OpenQuestion(Message):
        def __init__(self, agent: Agent) -> None:
            self.agent = agent
            super().__init__()

    def __init__(self, agent: Agent) -> None:
        super().__init__(id=f"desk-{agent.id}", classes="desk")
        self.agent = agent
        self.frame = 0

    def on_mount(self) -> None:
        self.border_title = self.agent.name
        self.redraw()

    def animate_frame(self) -> None:
        self.frame ^= 1
        self.redraw()

    def redraw(self) -> None:
        a = self.agent
        head, body = SPRITES[a.status][self.frame]
        sprite_style = a.status.color
        if a.status is Status.BLOCKED and self.frame:
            sprite_style = "bold red"
        asking = a.status is Status.ASKING
        border = ASK_COLOR if asking and self.frame else a.role.color
        self.styles.border = ("heavy" if asking else "round", border)
        t = Text()
        t.append(head, style=f"bold {sprite_style}" if asking else sprite_style)
        if asking:
            t.append(f" {a.question}", style=f"bold {ASK_COLOR}")
        t.append("\n")
        t.append(body, style="grey70")
        t.append("\n")
        t.append_text(badge(a.role.label, a.role.color))
        t.append(f" {a.ticket or ''}", style="bold")
        t.append("\n")
        t.append((a.task or "—")[:24], style="italic grey62")
        self.update(t)
        self.border_subtitle = f"● {a.status.label}"
        self.styles.border_subtitle_color = a.status.color

    def on_focus(self) -> None:
        self.post_message(self.Selected(self.agent))

    def on_click(self) -> None:
        self.focus()
        self.action_open_question()

    def action_open_question(self) -> None:
        if self.agent.status is Status.ASKING:
            self.post_message(self.OpenQuestion(self.agent))


class Room(Container):
    def __init__(self, name: str, agents: list[Agent]) -> None:
        super().__init__(classes="room")
        self.border_title = f"▣ {name}"
        self._agents = agents

    def compose(self) -> ComposeResult:
        for a in self._agents:
            yield Desk(a)


class PipelineBar(Static):
    """Thanh workflow: số ticket ở mỗi stage, kèm số câu hỏi đang chờ."""

    def show(self, tickets: list[Ticket], stages: Sequence[Stage]) -> None:
        t = Text()
        for i, s in enumerate(stages):
            here = [k for k in tickets if k.stage == i and k.state in ("active", "waiting")]
            asking = any(k.open_questions() for k in here)
            if asking:
                style = f"bold black on {ASK_COLOR}"
            elif here:
                style = "bold black on #3fbf3f"
            else:
                style = "#9e9e9e on #3a3a3a"
            t.append(f" {s.label} {len(here)} ", style=style)
            if i < len(stages) - 1:
                t.append(" ▶ ", style="grey50")
        done = sum(1 for k in tickets if k.state == "done")
        blocked = sum(1 for k in tickets if k.state == "blocked")
        questions = sum(len(k.open_questions()) for k in tickets)
        t.append(f"   ✓ {done}", style="bold #00afff")
        t.append(f"   ✗ {blocked}", style="bold #e04848")
        q_style = f"bold black on {ASK_COLOR}" if questions else "grey50"
        t.append("   ")
        t.append(f" ❓ {questions} câu hỏi ", style=q_style)
        self.update(t)


# --------------------------------------------------------------- detail panel
def render_agent(agent: Agent, question: Question | None) -> Text:
    r = agent.role
    t = Text()
    t.append(f"{agent.name}  ", style="bold")
    t.append_text(badge(r.label, r.color))
    t.append(f"\n{r.title}", style=r.color)
    t.append(f"\n{agent.room}", style="grey62")
    t.append("\n\nTrạng thái: ")
    t.append(agent.status.label, style=f"bold {agent.status.color}")
    t.append(f"\nTicket:     {agent.ticket or '—'}")
    t.append(f"\nViệc:       {agent.task or '—'}")
    t.append(f"\nĐã xong:    {agent.done_count} việc")
    if question:
        t.append(f"\n\n❓ Đang hỏi {question.id}", style=f"bold {ASK_COLOR}")
        t.append(f" · {question.tpl.location}", style="grey62")
        t.append(f"\n{question.tpl.issue}", style="grey85")
        t.append("\nEnter / click vào bàn để trả lời", style="italic grey50")
    t.append("\n\nNhiệm vụ:", style="bold")
    for d in r.duties:
        t.append(f"\n • {d}", style="grey70")
    return t


def render_ticket(ticket: Ticket, name_of, stages: Sequence[Stage]) -> Text:
    t = Text()
    t.append(f"{ticket.key}  ", style="bold")
    t.append_text(badge("+".join(s.upper() for s in ticket.scope), "#a8a8a8"))
    if ticket.auto:
        t.append(" ⚙ tự điều phối", style="#5fafff")
    t.append(f"\n{ticket.title}", style="grey85")
    if ticket.description:
        t.append(f"\n{ticket.description.strip()}", style="grey62")
    stage = "—" if ticket.state == "done" else stages[ticket.stage].label
    t.append(f"\n\nStage:     {stage} · {ticket.state}")
    t.append(f"\nQC fail:   {ticket.qc_fails}")
    who = ", ".join(name_of(a) for a in ticket.assignees) or "—"
    t.append(f"\nNgười làm: {who}")

    pending = ticket.open_questions()
    t.append(f"\n\n❓ Đang chờ trả lời ({len(pending)})", style=f"bold {ASK_COLOR}")
    if not pending:
        t.append("\n  —", style="grey50")
    for q in pending:
        mode = "dừng hẳn" if q.blocking else "song song"
        t.append(f"\n {q.id} ", style="bold")
        t.append(f"{name_of(q.agent_id)} · {q.tpl.location} · {mode}", style="grey62")
        t.append(f"\n   {q.tpl.issue}", style="grey85")

    done = ticket.decisions()
    t.append(f"\n\n✔ Quyết định đã chốt ({len(done)})", style="bold #3fbf3f")
    if not done:
        t.append("\n  —", style="grey50")
    for q in done:
        t.append(f"\n {q.id} ", style="bold")
        t.append(f"{name_of(q.agent_id)} · {q.tpl.location} · {q.answered_at}", style="grey62")
        t.append(f"\n   {q.tpl.issue}", style="grey70")
        t.append(f"\n   → {q.answer}", style="bold #3fbf3f")

    if ticket.handoffs:
        labels = {s.key: s.label for s in stages}
        t.append(f"\n\n📦 Bàn giao ({len(ticket.handoffs)})", style="bold #5fafff")
        for h in ticket.handoffs:
            color = {"qc_fail": "#e04848", "qc_pass": "#3fbf3f"}.get(h.kind, "grey62")
            t.append(f"\n {labels.get(h.stage, h.stage)} · {name_of(h.agent_id)}", style=color)
            t.append(f"\n   {h.summary}", style="grey85")
    return t


# --------------------------------------------------------------- usage panel
USAGE_REFRESH_SECONDS = 30
USAGE_BAR_CELLS = 10
USAGE_EMPTY = ("Chưa có dữ liệu · chạy agent, hoặc:\n"   # mỗi dòng ≤ 40 ký tự
               "agents-office usage --install-statusline")
WEEKDAYS = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")
MUTED = "grey50"


def usage_color(pct: float) -> str:
    return "#3fbf3f" if pct < 70 else "#d7d700" if pct < 90 else "#e04848"


def _usage_line(label: str, w: UsageWindow | None, now: datetime, weekly: bool,
                stale: bool) -> Text:
    t = Text(f"{label:<6}", style=MUTED if stale else "bold")
    if w is None:
        t.append("—", style=MUTED)
        return t
    if w.resets_at is not None and w.resets_at <= now:
        t.append("░" * USAGE_BAR_CELLS, style=MUTED)
        t.append("  đã reset", style=MUTED if stale else "italic grey62")
        return t
    color = MUTED if stale else usage_color(w.used_percentage)
    filled = min(USAGE_BAR_CELLS, round(w.used_percentage * USAGE_BAR_CELLS / 100))
    t.append("█" * filled, style=color)
    t.append("░" * (USAGE_BAR_CELLS - filled), style=MUTED if stale else "grey35")
    t.append(f"  {w.used_percentage:>3.0f}%", style=color if stale else f"bold {color}")
    if w.resets_at is not None:
        local = w.resets_at.astimezone()
        when = local.strftime("%H:%M")
        if weekly:
            when = f"{WEEKDAYS[local.weekday()]} {when}"
        t.append(f"  reset {when}", style=MUTED if stale else "grey62")
    return t


def render_usage(snap: UsageSnapshot | None, now: datetime | None = None) -> Text:
    """Nội dung panel usage: 2 dòng (5h, Tuần), mỗi dòng ≤ 40 ký tự; không dữ liệu thì 2 dòng
    hướng dẫn mờ."""
    if snap is None:
        return Text(USAGE_EMPTY, style=f"italic {MUTED}")
    now = now or datetime.now(timezone.utc)
    stale = snap.is_stale(now)
    t = _usage_line("5h", snap.five_hour, now, weekly=False, stale=stale)
    t.append("\n")
    t.append_text(_usage_line("Tuần", snap.seven_day, now, weekly=True, stale=stale))
    return t


def usage_subtitle(snap: UsageSnapshot | None, now: datetime | None = None) -> str:
    if snap is None:
        return ""
    at = snap.updated_at.astimezone().strftime("%H:%M")
    return f"cũ · {at}" if snap.is_stale(now) else f"cập nhật {at}"


class UsagePanel(Static):
    """Usage Claude (cửa sổ 5 giờ + tuần), đọc snapshot do `agents-office statusline` ghi.

    Tự đọc lại file mỗi 30 giây, không phụ thuộc nhịp giả lập."""

    def __init__(self, *, path: Path | None = None, id: str = "usage") -> None:
        super().__init__(id=id)
        self.path = path
        self.snapshot: UsageSnapshot | None = None

    def on_mount(self) -> None:
        self.border_title = "Usage Claude"
        self.refresh_usage()
        self.set_interval(USAGE_REFRESH_SECONDS, self.refresh_usage)

    def refresh_usage(self, now: datetime | None = None) -> None:
        self.snapshot = usage.load(self.path)
        now = now or datetime.now(timezone.utc)
        self.set_class(self.snapshot is not None and self.snapshot.is_stale(now), "stale")
        self.border_subtitle = usage_subtitle(self.snapshot, now)
        self.update(render_usage(self.snapshot, now))


# -------------------------------------------------------------- question box
class QuestionScreen(ModalScreen[str | None]):
    """Hộp câu hỏi giám đốc trả lời."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Để sau")]

    def __init__(self, q: Question, agent: Agent) -> None:
        super().__init__()
        self.q = q
        self.agent = agent

    def compose(self) -> ComposeResult:
        q, a = self.q, self.agent
        _, line = split_location(q.tpl.location)
        code = Syntax(q.tpl.snippet, lexer_for(q.tpl.location), theme="monokai",
                      line_numbers=True, start_line=line or 1, word_wrap=True)
        mode = ("Mọi việc còn lại đều phụ thuộc câu này, đang dừng hẳn." if q.blocking
                else "Vẫn đang làm phần độc lập trong lúc chờ.")
        with Vertical(id="qbox"):
            yield Static(Text(q.tpl.location, style="bold #00d7d7"), id="qloc")
            yield Static(code, id="qcode")
            yield Static(Group(Text(q.tpl.issue, style="bold"),
                               Text(mode, style="italic grey62")), id="qissue")
            opts = [Option(f"[{i + 1}] {o}" + ("   ← đề xuất" if i == q.tpl.suggested else ""))
                    for i, o in enumerate(q.tpl.options)]
            opts.append(Option(f"[{len(opts) + 1}] Trả lời khác…"))
            yield OptionList(*opts, id="qopts")
            yield Input(placeholder="Câu trả lời của bạn… (Enter gửi)", id="qfree")
            yield Static("Phím số để chọn · Enter xác nhận · Esc để sau", id="qhint")

    def on_mount(self) -> None:
        box = self.query_one("#qbox")
        box.border_title = (f"❓ {self.q.id} · {self.agent.name} ({self.agent.role.label}) "
                            f"hỏi · {self.q.ticket}")
        box.border_subtitle = f"hỏi lúc {self.q.asked_at}"
        opts = self.query_one(OptionList)
        opts.highlighted = self.q.tpl.suggested
        opts.focus()

    def _choose(self, idx: int) -> None:
        options = self.q.tpl.options
        if idx < len(options):
            self.dismiss(options[idx])
        elif idx == len(options):
            free = self.query_one("#qfree", Input)
            free.add_class("visible")
            free.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._choose(event.option_index)

    def on_key(self, event) -> None:
        if self.query_one("#qfree", Input).has_focus:
            return
        if event.character and event.character.isdigit():
            idx = int(event.character) - 1
            if 0 <= idx <= len(self.q.tpl.options):
                event.stop()
                self._choose(idx)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if event.value.strip():
            self.dismiss(event.value.strip())


# ------------------------------------------------------------- giao việc mới
class NewTicketScreen(ModalScreen[dict | None]):
    """Giám đốc giao việc: tiêu đề, mô tả, phạm vi, có để bộ điều phối tự chạy không."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Hủy"),
                Binding("ctrl+s", "submit", "Giao việc", priority=True)]

    def __init__(self, *, scopes: Sequence[str] = (), auto: bool = False,
                 can_auto: bool = False) -> None:
        super().__init__()
        self.scopes = list(scopes)  # rỗng: workflow không chia BE/FE
        self.auto = auto
        self.can_auto = can_auto

    def compose(self) -> ComposeResult:
        with Vertical(id="tbox"):
            yield Input(placeholder="Tiêu đề (bắt buộc)", id="t-title")
            yield TextArea(id="t-desc")
            if self.scopes:
                with Horizontal(id="t-scope"):
                    yield Label("Phạm vi:")
                    for i, sc in enumerate(self.scopes):
                        yield Checkbox(sc.upper(), value=i == 0, id=f"t-scope-{sc}")
            if self.can_auto:
                with Horizontal(id="t-auto-row"):
                    yield Switch(value=self.auto, id="t-auto")
                    yield Label("Tự điều phối: agent rảnh tự nhận, chạy lần lượt các bước")
            yield Static("Enter ở tiêu đề hoặc Ctrl+S: giao việc · Esc: hủy", id="t-hint")

    def on_mount(self) -> None:
        box = self.query_one("#tbox")
        box.border_title = "Giao việc mới"
        desc = self.query_one("#t-desc", TextArea)
        desc.border_title = "Mô tả yêu cầu (chi tiết, acceptance criteria, link…)"
        self.query_one("#t-title", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_submit()

    def action_submit(self) -> None:
        title = self.query_one("#t-title", Input).value.strip()
        if not title:
            self.app.bell()
            self.query_one("#t-title", Input).focus()
            return
        scope = tuple(sc for sc in self.scopes
                      if self.query_one(f"#t-scope-{sc}", Checkbox).value) or tuple(self.scopes[:1])
        auto = self.can_auto and self.query_one("#t-auto", Switch).value
        self.dismiss({"title": title, "description": self.query_one("#t-desc", TextArea).text.strip(),
                      "scope": scope or ("be",), "auto": auto})
