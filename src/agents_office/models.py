"""Mô hình dữ liệu: role, agent, ticket, các stage của workflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Status(Enum):
    IDLE = ("Rảnh", "#8a8a8a")
    WORKING = ("Đang làm", "#3fbf3f")
    WAITING = ("Chờ", "#d7d700")
    BLOCKED = ("Bị chặn", "#e04848")
    DONE = ("Xong", "#00afff")
    ASKING = ("Cần hỏi", "#ff5fd7")

    def __init__(self, label: str, color: str) -> None:
        self.label = label
        self.color = color


@dataclass(frozen=True)
class Role:
    key: str
    label: str  # nhãn ngắn hiển thị trên badge
    title: str  # tên đầy đủ
    color: str
    duties: tuple[str, ...]


@dataclass
class Agent:
    id: str
    name: str
    role: Role
    room: str
    status: Status = Status.IDLE
    task: str | None = None
    ticket: str | None = None
    cooldown: int = 0  # số tick giữ trạng thái DONE trước khi về IDLE
    done_count: int = 0
    question: str | None = None  # id câu hỏi đang chờ giám đốc trả lời


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    roles: tuple[str, ...]  # role cần cho stage; "@scope" = theo phạm vi BE/FE của ticket


@dataclass
class Ticket:
    key: str
    title: str
    scope: tuple[str, ...]  # ("be",), ("fe",) hoặc cả hai
    stage: int = 0
    progress: int = 0
    need: int = 3  # số tick cần để xong stage hiện tại
    qc_fails: int = 0
    state: str = "active"  # active | waiting | blocked | done
    assignees: list[str] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    handled_topics: set[tuple[str, str]] = field(default_factory=set)  # (role, topic)
    stage_asks: int = 0  # số câu đã hỏi trong stage hiện tại
    description: str = ""  # mô tả yêu cầu của giám đốc
    auto: bool = False  # True: bộ điều phối tự giao việc qua các stage
    handoffs: list[Handoff] = field(default_factory=list)  # kết quả từng bước, bàn giao bước sau
    last_qc: str | None = None  # PASS/FAIL gần nhất trong stage hiện tại
    stage_runs: dict[str, int] = field(default_factory=dict)  # stage → số lần đã bắt đầu

    def open_questions(self) -> list[Question]:
        return [q for q in self.questions if q.answer is None]

    def decisions(self) -> list[Question]:
        return [q for q in self.questions if q.answer is not None]


@dataclass(frozen=True)
class Handoff:
    """Một agent báo xong phần việc: tóm tắt để bước sau đọc."""

    stage: str
    agent_id: str
    summary: str
    kind: str = "done"  # done | qc_pass | qc_fail | returned


@dataclass(frozen=True)
class QuestionTemplate:
    """Mẫu điểm nhập nhằng trong code (dữ liệu giả lập)."""

    topic: str  # cùng topic = cùng điểm nhập nhằng; quyết định được dùng lại
    location: str  # file:line
    snippet: str
    issue: str
    options: tuple[str, ...]
    suggested: int  # index phương án nhân viên đề xuất


@dataclass
class Question:
    id: str
    ticket: str
    agent_id: str
    stage: str
    tpl: QuestionTemplate
    blocking: bool  # True: mọi việc còn lại đều phụ thuộc → dừng hẳn
    asked_at: str
    task_before: str | None = None
    age: int = 0
    answer: str | None = None
    answered_at: str | None = None
