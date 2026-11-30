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
