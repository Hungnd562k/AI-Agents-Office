"""Giả lập luồng việc — chỉ để UI có chuyển động, chưa có backend thật."""

from __future__ import annotations

import random
from datetime import datetime
from itertools import count

from agents_office.models import Agent, Question, Status, Ticket
from agents_office.questions import QUESTION_BANK
from agents_office.roster import DEFAULT_ROSTER, SAMPLE_TICKETS, STAGES, TASKS, build_roster

MAX_QC_FAILS = 2  # theo AGENTS.md: vẫn FAIL sau hai vòng sửa → dừng trước release
ASK_CHANCE = 0.12  # xác suất mỗi tick một agent gặp điểm nhập nhằng
MAX_ASKS_PER_STAGE = 2
BLOCKING_CHANCE = 0.35  # xác suất câu hỏi chặn toàn bộ phần việc còn lại
REMIND_EVERY = 12  # tick


def _now() -> str:
    return datetime.now().strftime("%H:%M")


class SimulatedOffice:
    """Cài đặt `OfficeSource` bằng dữ liệu giả lập."""

    description = "dữ liệu giả lập"
    roster = DEFAULT_ROSTER  # kịch bản giả lập dựa trên các role CD_NOVA_AI

    def __init__(self, seed: int | None = None) -> None:
        self.rng = random.Random(seed)
        self.agents: list[Agent] = build_roster()
        self.tickets: list[Ticket] = []
        self._new_questions: list[Question] = []  # app lấy qua drain_new_questions()
        self._ids = count(1201)
        self._qids = count(1)
        self._samples = list(SAMPLE_TICKETS)
        self.rng.shuffle(self._samples)
        for _ in range(3):
            self.new_ticket()

    # ------------------------------------------------------------------ API
    def agent(self, agent_id: str) -> Agent:
        return next(a for a in self.agents if a.id == agent_id)

    def ticket(self, key: str) -> Ticket:
        return next(t for t in self.tickets if t.key == key)

    def question(self, qid: str) -> Question:
        return next(q for t in self.tickets for q in t.questions if q.id == qid)

    def open_questions(self) -> list[Question]:
        return [q for t in self.tickets for q in t.open_questions()]

    def drain_new_questions(self) -> list[Question]:
        out, self._new_questions = self._new_questions, []
        return out

    def new_ticket(self, title: str | None = None, description: str = "",
                   auto: bool = False, scope: tuple[str, ...] | None = None) -> Ticket:
        if title is None:
            title, scope = self._samples[len(self.tickets) % len(self._samples)]
        else:
            scope = scope or self.rng.choice([("be",), ("fe",), ("be", "fe")])
        t = Ticket(key=f"HDBCD-{next(self._ids)}", title=title, scope=scope,
                   need=self.rng.randint(2, 4), state="waiting", description=description)
        self.tickets.append(t)
        return t

    def answer(self, qid: str, text: str) -> str:
        """Giám đốc trả lời một câu hỏi. Trả về dòng log."""
        q = self.question(qid)
        q.answer, q.answered_at = text, _now()
        a = self.agent(q.agent_id)
        if a.question == q.id:
            a.question = None
            if a.status is Status.ASKING:
                a.status, a.task = Status.WORKING, q.task_before
        return (f"[#ff5fd7]✔ Giám đốc[/] trả lời {q.id} ({q.ticket}): "
                f"[i]{text}[/] → {a.name} làm tiếp")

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
            self._maybe_ask(t, log)
            pending = t.open_questions()
            for q in pending:
                q.age += 1
                if q.age % REMIND_EVERY == 0:
                    log.append(f"[#ff5fd7]⏰ {self.agent(q.agent_id).name}[/] nhắc lại "
                               f"{q.id} ({t.key}), đã chờ {q.age} nhịp")
            if any(q.blocking for q in pending):
                continue  # mọi việc còn lại phụ thuộc câu trả lời
            if pending and t.progress >= t.need - 1:
                continue  # phần độc lập đã xong, chỉ còn phần chờ trả lời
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
        t.state, t.progress, t.need = "active", 0, self.rng.randint(3, 6)
        t.stage_asks = 0
        names = ", ".join(f"{a.name}({a.role.label})" for a in picked)
        log.append(f"[b]{t.key}[/] → [i]{stage.label}[/]: giao cho {names}")

    def _maybe_ask(self, t: Ticket, log: list[str]) -> None:
        if t.stage_asks >= MAX_ASKS_PER_STAGE:
            return
        for aid in t.assignees:
            a = self.agent(aid)
            bank = QUESTION_BANK.get(a.role.key)
            if a.status is not Status.WORKING or not bank or self.rng.random() > ASK_CHANCE:
                continue
            open_topics = {q.tpl.topic for q in t.open_questions()}
            cands = [tpl for tpl in bank
                     if (a.role.key, tpl.topic) not in t.handled_topics
                     and tpl.topic not in open_topics]
            if not cands:
                continue
            tpl = self.rng.choice(cands)
            t.handled_topics.add((a.role.key, tpl.topic))

            decided = next((q for q in t.decisions() if q.tpl.topic == tpl.topic), None)
            if decided:
                log.append(f"[#00d7d7]📖 {a.name}({a.role.label})[/] dùng lại quyết định "
                           f"{decided.id}: [i]{decided.answer}[/], không hỏi lại")
                return

            q = Question(id=f"Q-{next(self._qids)}", ticket=t.key, agent_id=a.id,
                         stage=STAGES[t.stage].key, tpl=tpl,
                         blocking=self.rng.random() < BLOCKING_CHANCE,
                         asked_at=_now(), task_before=a.task)
            t.questions.append(q)
            t.stage_asks += 1
            a.status, a.question = Status.ASKING, q.id
            a.task = ("Dừng: chờ trả lời" if q.blocking
                      else "Làm phần độc lập, chờ trả lời")
            self._new_questions.append(q)
            mode = "dừng hẳn" if q.blocking else "làm phần độc lập"
            log.append(f"[#ff5fd7]❓ {a.name}({a.role.label})[/] hỏi {q.id} ({t.key}) "
                       f"tại {tpl.location}, {mode}")
            return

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
