"""Các widget: bàn làm việc, phòng, thanh pipeline, panel chi tiết."""

from __future__ import annotations

from rich.text import Text
from textual.containers import Container
from textual.message import Message
from textual.widgets import Static

from agents_office.models import Agent, Status, Ticket
from agents_office.roster import STAGES

# Sprite ASCII: (đầu, thân) theo trạng thái, 2 frame cho animation
SPRITES: dict[Status, list[tuple[str, str]]] = {
    Status.WORKING: [(" ( •_•)  ", " ⌐[▤▤]╮ "), (" ( •_•)  ", " ╭[▤▤]¬ ")],
    Status.IDLE: [(" ( -_-) z", "  [__]  "), (" ( -_-) Z", "  [__]  ")],
    Status.WAITING: [(" ( ._.)  ", "  [__]… "), (" ( ._.)  ", "  [__] …")],
    Status.BLOCKED: [(" ( >_<) !", "  [!!]  "), (" ( >_<)  ", "  [!!]  ")],
    Status.DONE: [(" ( ^_^) b", "  [OK]  "), (" ( ^o^) b", "  [OK]  ")],
}


def badge(label: str, color: str) -> Text:
    return Text(f" {label} ", style=f"bold black on {color}")


class Desk(Static, can_focus=True):
    """Một bàn làm việc của agent."""

    class Selected(Message):
        def __init__(self, agent: Agent) -> None:
            self.agent = agent
            super().__init__()

    def __init__(self, agent: Agent) -> None:
        super().__init__(id=f"desk-{agent.id}", classes="desk")
        self.agent = agent
        self.frame = 0

    def on_mount(self) -> None:
        self.styles.border = ("round", self.agent.role.color)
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
        t = Text()
        t.append(head, style=sprite_style)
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


class Room(Container):
    def __init__(self, name: str, agents: list[Agent]) -> None:
        super().__init__(classes="room")
        self.border_title = f"▣ {name}"
        self._agents = agents

    def compose(self):
        for a in self._agents:
            yield Desk(a)


class PipelineBar(Static):
    """Thanh workflow: số ticket ở mỗi stage."""

    def show(self, tickets: list[Ticket]) -> None:
        t = Text()
        for i, s in enumerate(STAGES):
            n = sum(1 for k in tickets if k.stage == i and k.state in ("active", "waiting"))
            style = "bold black on green3" if n else "grey62 on grey23"
            t.append(f" {s.label} {n} ", style=style)
            if i < len(STAGES) - 1:
                t.append(" ▶ ", style="grey50")
        done = sum(1 for k in tickets if k.state == "done")
        blocked = sum(1 for k in tickets if k.state == "blocked")
        t.append(f"   ✓ {done}", style="bold deep_sky_blue1")
        t.append(f"   ✗ {blocked}", style="bold red3")
        self.update(t)


class AgentDetail(Static):
    def show(self, agent: Agent | None) -> None:
        if agent is None:
            self.update(Text("Chọn một nhân viên (Tab / click)", style="grey50"))
            return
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
        t.append("\n\nNhiệm vụ:", style="bold")
        for d in r.duties:
            t.append(f"\n • {d}", style="grey70")
        self.update(t)
