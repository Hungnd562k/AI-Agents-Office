"""Event log JSONL: định dạng, ghi an toàn, và `EventLogOffice` dựng trạng thái từ log.

Mỗi dòng là một event JSON:  {"v": 1, "ts": "...", "type": "...", "by": "...", ...}
Agent/hook/giám đốc cùng ghi (append + flock) vào một file; UI đọc lại và dựng trạng thái.
Đặc tả đầy đủ: docs/events.md.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.markup import escape

from agents_office.models import Agent, Handoff, Question, QuestionTemplate, Status, Ticket
from agents_office.roster import Roster, resolve_roster

VERSION = 1
DEFAULT_PATH = Path(".office/events.jsonl")
ENV_PATH = "AGENTS_OFFICE_EVENTS"
DONE_COOLDOWN = 2  # nhịp giữ trạng thái DONE trước khi về IDLE

STATUS_BY_NAME = {s.name.lower(): s for s in Status}

# type → các field bắt buộc
REQUIRED: dict[str, tuple[str, ...]] = {
    "ticket_created": ("ticket", "title"),
    "stage_started": ("ticket", "stage"),
    "stage_progress": ("ticket", "progress"),
    "stage_finished": ("ticket",),
    "agent_status": ("agent", "status"),
    "question_asked": ("question", "ticket", "agent", "topic", "location", "issue", "options"),
    "question_answered": ("question", "answer"),
    "decision_reused": ("ticket", "agent", "question"),
    "qc_result": ("ticket", "result"),
    "ticket_blocked": ("ticket",),
    "ticket_returned": ("ticket", "stage"),
    "handoff": ("ticket", "agent", "summary"),
    "ticket_done": ("ticket",),
    "log": ("message",),
    # nối một phiên Claude Code với agent/ticket; số liệu đọc từ transcript (xem metrics.py)
    "session": ("agent", "session"),
}


def default_path() -> Path:
    return Path(os.environ.get(ENV_PATH) or DEFAULT_PATH)


def _hhmm(ts: str | None) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%H:%M") if ts else "--:--"
    except ValueError:
        return "--:--"


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


# --------------------------------------------------------------------- ghi
def append_event(path: Path, type_: str, by: str = "system", **fields: Any) -> dict[str, Any]:
    """Ghi một event (một dòng) vào cuối log, có khóa để nhiều tiến trình ghi an toàn."""
    if type_ not in REQUIRED:
        raise ValueError(f"loại event không hỗ trợ: {type_}")
    missing = [k for k in REQUIRED[type_] if fields.get(k) in (None, "")]
    if missing:
        raise ValueError(f"{type_} thiếu field: {', '.join(missing)}")
    event = {"v": VERSION, "ts": datetime.now().isoformat(timespec="seconds"),
             "type": type_, "by": by, **fields}
    line = json.dumps(event, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return event


# --------------------------------------------------------------------- đọc
class EventReader:
    """Đọc tăng dần: mỗi lần gọi `read_new()` trả về các event hoàn chỉnh mới ghi thêm."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._offset = 0
        self._partial = b""

    def read_new(self) -> Iterator[dict[str, Any] | str]:
        """Yield event (dict) hoặc chuỗi lỗi cho dòng hỏng."""
        try:
            with open(self.path, "rb") as f:
                f.seek(self._offset)
                chunk = f.read()
        except FileNotFoundError:
            return
        self._offset += len(chunk)
        data = self._partial + chunk
        *lines, self._partial = data.split(b"\n")  # dòng cuối chưa có \n: đang ghi dở
        for raw in lines:
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                yield f"dòng JSON hỏng: {raw[:60]!r}"
                continue
            if not isinstance(event, dict) or "type" not in event:
                yield f"event thiếu 'type': {raw[:60]!r}"
                continue
            yield event


def find_answer(path: Path, qid: str) -> str | None:
    for event in EventReader(path).read_new():
        if isinstance(event, dict) and event.get("type") == "question_answered" \
                and event.get("question") == qid:
            return str(event.get("answer"))
    return None


def find_decision(path: Path, ticket: str, topic: str) -> tuple[str, str] | None:
    """(question id, answer) của quyết định đã chốt cho (ticket, topic), nếu có."""
    topics: dict[str, str] = {}
    found: tuple[str, str] | None = None
    for event in EventReader(path).read_new():
        if not isinstance(event, dict):
            continue
        if event.get("type") == "question_asked" and event.get("ticket") == ticket:
            topics[event.get("question")] = event.get("topic")
        elif event.get("type") == "question_answered" and topics.get(event.get("question")) == topic:
            found = (event["question"], str(event.get("answer")))
    return found


@dataclass
class AskResult:
    question: str
    answer: str | None  # None: chưa có (không chờ, hoặc hết thời gian)
    reused: bool = False  # True: dùng lại quyết định đã chốt, không hỏi mới


def ask(path: Path, *, ticket: str, agent: str, topic: str, location: str, issue: str,
        options: list[str], suggested: int = 0, snippet: str = "", blocking: bool = False,
        stage: str | None = None, qid: str | None = None, wait: bool = True,
        timeout: float | None = None) -> AskResult:
    """Agent hỏi giám đốc. Có quyết định cùng (ticket, topic) thì dùng lại ngay."""
    decided = find_decision(path, ticket, topic)
    if decided:
        append_event(path, "decision_reused", by=agent, ticket=ticket, agent=agent,
                     question=decided[0])
        return AskResult(decided[0], decided[1], reused=True)
    qid = qid or new_id("Q")
    append_event(path, "question_asked", by=agent, question=qid, ticket=ticket, agent=agent,
                 topic=topic, location=location, snippet=snippet, issue=issue,
                 options=list(options), suggested=suggested, blocking=blocking,
                 **({"stage": stage} if stage else {}))
    answer = wait_answer(path, qid, timeout=timeout) if wait else None
    return AskResult(qid, answer)


def wait_answer(path: Path, qid: str, timeout: float | None = None,
                interval: float = 0.5) -> str | None:
    """Chờ giám đốc trả lời câu hỏi `qid`. Hết `timeout` (giây) thì trả None."""
    reader = EventReader(path)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        for event in reader.read_new():
            if isinstance(event, dict) and event.get("type") == "question_answered" \
                    and event.get("question") == qid:
                return str(event.get("answer"))
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(interval)


# ----------------------------------------------------------- EventLogOffice
class EventLogOffice:
    """Cài đặt `OfficeSource` bằng cách dựng lại trạng thái từ event log."""

    def __init__(self, path: Path | str | None = None, roster: Roster | None = None) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.roster = roster if roster is not None else resolve_roster()
        self.agents: list[Agent] = self.roster.build_agents()
        self.tickets: list[Ticket] = []
        self._agents = {a.id: a for a in self.agents}
        self._tickets: dict[str, Ticket] = {}
        self._questions: dict[str, Question] = {}
        self._new_questions: list[Question] = []
        self._reader = EventReader(self.path)
        self._pending_log: list[str] = []
        self._pending_log.extend(self._read())  # replay toàn bộ log hiện có

    @property
    def description(self) -> str:
        return f"event log: {self.path}"

    # ------------------------------------------------------------- truy vấn
    def agent(self, agent_id: str) -> Agent:
        return self._agents[agent_id]

    def ticket(self, key: str) -> Ticket:
        return self._tickets[key]

    def question(self, qid: str) -> Question:
        return self._questions[qid]

    def open_questions(self) -> list[Question]:
        return [q for t in self.tickets for q in t.open_questions()]

    # ------------------------------------------------------------ hành động
    def tick(self) -> list[str]:
        log, self._pending_log = self._pending_log, []
        for a in self.agents:
            if a.status is Status.DONE and a.cooldown > 0:
                a.cooldown -= 1
                if a.cooldown == 0:
                    a.status, a.task, a.ticket = Status.IDLE, None, None
        log.extend(self._read())
        return log

    def drain_new_questions(self) -> list[Question]:
        out = [q for q in self._new_questions if q.answer is None]
        self._new_questions = []
        return out

    def answer(self, qid: str, text: str) -> str:
        append_event(self.path, "question_answered", by="director", question=qid, answer=text)
        return self._flush_now()

    def new_ticket(self, title: str | None = None, description: str = "",
                   auto: bool = False, scope: tuple[str, ...] = ("be",)) -> Ticket:
        key = new_id("DIR")
        extra: dict[str, Any] = {"description": description} if description else {}
        if auto:
            extra["auto"] = True
        append_event(self.path, "ticket_created", by="director", ticket=key,
                     title=title or "Ticket mới", scope=list(scope), **extra)
        self._flush_now()  # dòng "mới: …" của chính event này do app tự log
        return self._tickets[key]

    def retry(self, key: str, reason: str = "giám đốc cho chạy lại") -> str:
        """Ticket BLOCKED → chờ lại ở stage hiện tại (bộ điều phối sẽ giao tiếp)."""
        t = self._tickets[key]
        append_event(self.path, "ticket_returned", by="director", ticket=key,
                     stage=self.roster.stages[t.stage].key, reason=reason)
        return self._flush_now()

    # ------------------------------------------------------------- nội bộ
    def _flush_now(self) -> str:
        """Đọc ngay phần mới (gồm event vừa ghi) để UI cập nhật tức thì."""
        lines = self._read()
        if not lines:
            return ""
        self._pending_log.extend(lines[:-1])
        return lines[-1]

    def _read(self) -> list[str]:
        log: list[str] = []
        for event in self._reader.read_new():
            if isinstance(event, str):
                log.append(f"[red]⚠ {escape(event)}[/]")
                continue
            try:
                line = self._apply(event)
            except _Skip as e:
                line = f"[red]⚠ bỏ qua {escape(str(event.get('type')))}: {escape(str(e))}[/]"
            if line:
                log.append(line)
        return log

    def _apply(self, e: dict[str, Any]) -> str | None:
        type_ = e["type"]
        if type_ not in REQUIRED:
            raise _Skip("loại event không hỗ trợ")
        if e.get("v", VERSION) > VERSION:
            raise _Skip(f"phiên bản {e.get('v')} mới hơn app (v{VERSION})")
        missing = [k for k in REQUIRED[type_] if e.get(k) in (None, "")]
        if missing:
            raise _Skip(f"thiếu field {', '.join(missing)}")
        return getattr(self, f"_on_{type_}")(e)

    def _get_ticket(self, e: dict[str, Any]) -> Ticket:
        t = self._tickets.get(e["ticket"])
        if t is None:
            raise _Skip(f"không có ticket {e['ticket']}")
        return t

    def _get_agent(self, agent_id: str) -> Agent:
        a = self._agents.get(agent_id)
        if a is None:
            raise _Skip(f"không có agent {agent_id}")
        return a

    def _name(self, a: Agent) -> str:
        return f"{escape(a.name)}({a.role.label})"

    def _release(self, t: Ticket, status: Status) -> None:
        for aid in t.assignees:
            a = self._agents.get(aid)
            if a is None or a.ticket != t.key:
                continue
            a.status = status
            if status is Status.DONE:
                a.done_count += 1
                a.cooldown = DONE_COOLDOWN
        t.assignees = []

    # ---------------------------------------------------------- handlers
    def _on_ticket_created(self, e: dict[str, Any]) -> str:
        key = e["ticket"]
        if key in self._tickets:
            raise _Skip(f"ticket {key} đã tồn tại")
        scope = tuple(e.get("scope") or ("be",))
        t = Ticket(key=key, title=str(e["title"]), scope=scope, state="waiting",
                   description=str(e.get("description") or ""), auto=bool(e.get("auto")))
        self._tickets[key] = t
        self.tickets.append(t)
        return f"[b]{escape(key)}[/] mới: {escape(t.title)}"

    def _on_stage_started(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        index = self.roster.stage_index(e["stage"])
        if index is None:
            raise _Skip(f"stage không hợp lệ {e['stage']}")
        assignees = [self._get_agent(aid) for aid in e.get("assignees") or []]
        warn = ""
        if t.open_questions():
            warn = (f" [red]⚠ còn {len(t.open_questions())} câu hỏi chưa trả lời "
                    f"ở stage trước[/]")
        for aid in t.assignees:  # người cũ không còn trong stage mới
            a = self._agents.get(aid)
            if a and a.ticket == t.key and a not in assignees:
                a.status, a.task, a.ticket = Status.IDLE, None, None
        t.stage = index
        t.state, t.progress, t.stage_asks, t.last_qc = "active", 0, 0, None
        key = self.roster.stages[index].key
        t.stage_runs[key] = t.stage_runs.get(key, 0) + 1
        t.need = int(e.get("need") or t.need)
        t.assignees = [a.id for a in assignees]
        stage = self.roster.stages[t.stage]
        for a in assignees:
            a.status, a.ticket, a.question = Status.WORKING, t.key, None
            a.task = self.roster.task_for(stage, a.role.key)
        names = ", ".join(self._name(a) for a in assignees) or "chưa giao"
        return f"[b]{escape(t.key)}[/] → [i]{stage.label}[/]: {names}{warn}"

    def _on_stage_progress(self, e: dict[str, Any]) -> None:
        t = self._get_ticket(e)
        t.progress = int(e["progress"])
        if e.get("need"):
            t.need = int(e["need"])

    def _on_stage_finished(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        warn = ""
        if t.open_questions():
            warn = f" [red]⚠ đóng stage khi còn {len(t.open_questions())} câu hỏi mở[/]"
        label = self.roster.stages[t.stage].label
        self._release(t, Status.DONE)
        if t.stage + 1 >= len(self.roster.stages):
            t.state = "done"
            return f"[b green]{escape(t.key)}[/] hoàn tất ✓{warn}"
        t.stage += 1
        t.state, t.progress = "waiting", 0
        return f"[b]{escape(t.key)}[/] xong [i]{label}[/]{warn}"

    def _on_agent_status(self, e: dict[str, Any]) -> str | None:
        a = self._get_agent(e["agent"])
        status = STATUS_BY_NAME.get(str(e["status"]).lower())
        if status is None:
            raise _Skip(f"trạng thái không hợp lệ {e['status']}")
        if status is Status.DONE and a.status is not Status.DONE:
            a.done_count += 1
            a.cooldown = DONE_COOLDOWN
        if status is Status.WORKING and a.question:
            q = self._questions.get(a.question)
            if q is not None and q.answer is None:
                status = Status.ASKING  # vẫn làm phần độc lập nhưng còn giơ tay chờ trả lời
        a.status = status
        if "task" in e:
            a.task = e["task"]
        if "ticket" in e:
            a.ticket = e["ticket"]
        if status is Status.IDLE:
            a.task = a.ticket = None
        return None

    def _on_question_asked(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        a = self._get_agent(e["agent"])
        qid = e["question"]
        if qid in self._questions:
            raise _Skip(f"câu hỏi {qid} đã tồn tại")
        options = tuple(str(o) for o in e["options"])
        if not options:
            raise _Skip("options rỗng")
        suggested = int(e.get("suggested") or 0)
        tpl = QuestionTemplate(topic=str(e["topic"]), location=str(e["location"]),
                               snippet=str(e.get("snippet") or ""), issue=str(e["issue"]),
                               options=options,
                               suggested=suggested if 0 <= suggested < len(options) else 0)
        q = Question(id=qid, ticket=t.key, agent_id=a.id,
                     stage=str(e.get("stage") or self.roster.stages[t.stage].key), tpl=tpl,
                     blocking=bool(e.get("blocking")), asked_at=_hhmm(e.get("ts")),
                     task_before=a.task)
        self._questions[qid] = q
        t.questions.append(q)
        t.stage_asks += 1
        t.handled_topics.add((a.role.key, tpl.topic))
        a.status, a.question, a.ticket = Status.ASKING, qid, t.key
        a.task = "Dừng: chờ trả lời" if q.blocking else "Làm phần độc lập, chờ trả lời"
        self._new_questions.append(q)
        mode = "dừng hẳn" if q.blocking else "làm phần độc lập"
        return (f"[#ff5fd7]❓ {self._name(a)}[/] hỏi {escape(qid)} ({escape(t.key)}) "
                f"tại {escape(tpl.location)}, {mode}")

    def _on_question_answered(self, e: dict[str, Any]) -> str:
        q = self._questions.get(e["question"])
        if q is None:
            raise _Skip(f"không có câu hỏi {e['question']}")
        if q.answer is not None:
            raise _Skip(f"{q.id} đã được trả lời")
        q.answer, q.answered_at = str(e["answer"]), _hhmm(e.get("ts"))
        a = self._agents[q.agent_id]
        if a.question == q.id:
            a.question = None
            if a.status is Status.ASKING:
                a.status, a.task = Status.WORKING, q.task_before
        return (f"[#ff5fd7]✔ Giám đốc[/] trả lời {escape(q.id)} ({escape(q.ticket)}): "
                f"[i]{escape(q.answer)}[/] → {escape(a.name)} làm tiếp")

    def _on_decision_reused(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        a = self._get_agent(e["agent"])
        q = self._questions.get(e["question"])
        if q is not None:
            t.handled_topics.add((a.role.key, q.tpl.topic))
        answer = escape(q.answer or "?") if q else "?"
        return (f"[#00d7d7]📖 {self._name(a)}[/] dùng lại quyết định "
                f"{escape(e['question'])}: [i]{answer}[/], không hỏi lại")

    def _on_qc_result(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        result = str(e["result"]).upper()
        if result in ("PASS", "FAIL"):
            t.last_qc = result
        if result == "FAIL":
            t.qc_fails += 1
            return f"[b]{escape(t.key)}[/] QC [red]FAIL[/] (vòng {t.qc_fails})"
        if result == "PASS":
            return f"[b]{escape(t.key)}[/] QC [green]PASS[/]"
        raise _Skip(f"kết quả QC không hợp lệ {e['result']}")

    def _on_ticket_done(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        warn = ""
        if t.open_questions():
            warn = f" [red]⚠ còn {len(t.open_questions())} câu hỏi chưa trả lời[/]"
        self._release(t, Status.DONE)
        t.state = "done"
        reason = f": {escape(str(e['reason']))}" if e.get("reason") else ""
        return f"[b green]{escape(t.key)}[/] hoàn tất ✓{reason}{warn}"

    def _on_handoff(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        a = self._get_agent(e["agent"])
        stage = str(e.get("stage") or self.roster.stages[t.stage].key)
        t.handoffs.append(Handoff(stage, a.id, str(e["summary"]), str(e.get("kind") or "done")))
        return f"{self._name(a)}: {escape(t.key)}: {escape(str(e['summary']))}"

    def _on_ticket_returned(self, e: dict[str, Any]) -> str:
        """Quay ticket về một stage trước (QC/review FAIL → sửa lại)."""
        t = self._get_ticket(e)
        index = self.roster.stage_index(e["stage"])
        if index is None:
            raise _Skip(f"stage không hợp lệ {e['stage']}")
        self._release(t, Status.DONE)
        t.stage, t.state, t.progress = index, "waiting", 0
        reason = f": {escape(str(e['reason']))}" if e.get("reason") else ""
        return (f"[b]{escape(t.key)}[/] [#ffaf00]quay lại[/] "
                f"[i]{self.roster.stages[index].label}[/]{reason}")

    def _on_ticket_blocked(self, e: dict[str, Any]) -> str:
        t = self._get_ticket(e)
        self._release(t, Status.BLOCKED)
        t.state = "blocked"
        reason = f": {escape(str(e['reason']))}" if e.get("reason") else ""
        return f"[b red]{escape(t.key)}[/] [red]BLOCKED[/]{reason}"

    def _on_session(self, e: dict[str, Any]) -> None:
        return None  # chỉ dùng cho số liệu, không đổi trạng thái office

    def _on_log(self, e: dict[str, Any]) -> str:
        who = ""
        if e.get("agent") in self._agents:
            who = f"{self._name(self._agents[e['agent']])}: "
        return f"{who}{escape(str(e['message']))}"


class _Skip(Exception):
    """Event không áp dụng được; ghi cảnh báo vào log và bỏ qua."""
