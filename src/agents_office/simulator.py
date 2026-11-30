"""Giả lập luồng việc — chỉ để UI có chuyển động, chưa có backend thật."""

from __future__ import annotations

import random
from itertools import count

from agents_office.models import Agent, Status, Ticket
from agents_office.roster import SAMPLE_TICKETS, STAGES, TASKS, build_roster

MAX_QC_FAILS = 2  # theo AGENTS.md: vẫn FAIL sau hai vòng sửa → dừng trước release


class Office:
    def __init__(self, seed: int | None = None) -> None:
        self.rng = random.Random(seed)
        self.agents: list[Agent] = build_roster()
        self.tickets: list[Ticket] = []
        self._ids = count(1201)
        self._samples = list(SAMPLE_TICKETS)
        self.rng.shuffle(self._samples)
        for _ in range(3):
            self.new_ticket()

    # ------------------------------------------------------------------ API
    def agent(self, agent_id: str) -> Agent:
        return next(a for a in self.agents if a.id == agent_id)

    def new_ticket(self, title: str | None = None) -> Ticket:
        if title is None:
            title, scope = self._samples[len(self.tickets) % len(self._samples)]
        else:
            scope = self.rng.choice([("be",), ("fe",), ("be", "fe")])
        t = Ticket(key=f"HDBCD-{next(self._ids)}", title=title, scope=scope,
                   need=self.rng.randint(2, 4), state="waiting")
        self.tickets.append(t)
        return t

    def tick(self) -> list[str]:
        """Chạy 1 bước; trả về các dòng log."""
        log: list[str] = []
        for a in self.agents:
            if a.status in (Status.DONE, Status.BLOCKED):
                a.cooldown -= 1
                if a.cooldown <= 0:
                    a.status, a.task, a.ticket = Status.IDLE, None, None

        for t in self.tickets:
            if t.state in ("done", "blocked"):
                continue
            if t.state == "waiting":
                self._try_staff(t, log)
                continue
            t.progress += 1
            if t.progress >= t.need:
                self._finish_stage(t, log)
        return log

    # ------------------------------------------------------------ internals
    def _roles_for(self, t: Ticket) -> list[str]:
        roles: list[str] = []
        for r in STAGES[t.stage].roles:
            roles.extend(t.scope if r == "@scope" else (r,))
        return roles

    def _try_staff(self, t: Ticket, log: list[str]) -> None:
        stage = STAGES[t.stage]
        picked: list[Agent] = []
        for role in self._roles_for(t):
            free = [a for a in self.agents
                    if a.role.key == role and a.status in (Status.IDLE, Status.DONE)
                    and a not in picked]
            if not free:
                return  # chưa đủ người, tiếp tục chờ
            picked.append(self.rng.choice(free))
        for a in picked:
            a.status, a.ticket = Status.WORKING, t.key
            a.task = TASKS.get((stage.key, a.role.key), stage.label)
        t.assignees = [a.id for a in picked]
        t.state, t.progress, t.need = "active", 0, self.rng.randint(2, 5)
        names = ", ".join(f"{a.name}({a.role.label})" for a in picked)
        log.append(f"[b]{t.key}[/] → [i]{stage.label}[/]: giao cho {names}")

    def _release(self, t: Ticket, status: Status = Status.DONE) -> None:
        for aid in t.assignees:
            a = self.agent(aid)
            a.status, a.cooldown = status, (2 if status is Status.DONE else 6)
            if status is Status.DONE:
                a.done_count += 1
        t.assignees = []

    def _finish_stage(self, t: Ticket, log: list[str]) -> None:
        stage = STAGES[t.stage]
        if stage.key == "qc" and self.rng.random() < 0.3:
            t.qc_fails += 1
            if t.qc_fails > MAX_QC_FAILS:
                for aid in t.assignees:
                    self.agent(aid).task = "BLOCKED — chờ người dùng"
                self._release(t, Status.BLOCKED)
                t.state = "blocked"
                log.append(f"[b red]{t.key}[/] QC FAIL lần {t.qc_fails} → "
                           f"[red]BLOCKED[/], dừng trước release")
                return
            self._release(t)
            t.stage = next(i for i, s in enumerate(STAGES) if s.key == "build")
            t.state = "waiting"
            log.append(f"[b]{t.key}[/] QC [red]FAIL[/] (vòng {t.qc_fails}) → trả về Build")
            return

        self._release(t)
        if stage.key == "qc":
            log.append(f"[b]{t.key}[/] QC [green]PASS[/]")
        if t.stage + 1 >= len(STAGES):
            t.state = "done"
            log.append(f"[b green]{t.key}[/] hoàn tất ✓")
            return
        t.stage += 1
        t.state = "waiting"
