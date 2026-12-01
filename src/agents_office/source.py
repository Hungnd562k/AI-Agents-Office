"""Interface nguồn dữ liệu của văn phòng.

UI (`app.py`) chỉ nói chuyện với văn phòng qua `OfficeSource`. Giả lập hiện tại là
`SimulatedOffice`; backend thật (đọc event log, hook của agent…) chỉ cần cài đặt
cùng interface này là UI chạy được, không phải sửa app.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from agents_office.models import Agent, Question, Ticket
from agents_office.roster import Roster


@runtime_checkable
class OfficeSource(Protocol):
    agents: list[Agent]
    tickets: list[Ticket]
    roster: Roster  # phòng, stage… để UI vẽ

    @property
    def description(self) -> str:
        """Mô tả ngắn nguồn dữ liệu, hiện trong log lúc mở app."""
        ...

    # ------------------------------------------------------------- truy vấn
    def agent(self, agent_id: str) -> Agent: ...

    def ticket(self, key: str) -> Ticket: ...

    def question(self, qid: str) -> Question: ...

    def open_questions(self) -> list[Question]: ...

    # ------------------------------------------------------------ hành động
    def tick(self) -> list[str]:
        """Cập nhật trạng thái một nhịp; trả về các dòng log (Rich markup)."""
        ...

    def drain_new_questions(self) -> list[Question]:
        """Lấy (và xóa) các câu hỏi mới phát sinh từ lần gọi trước, để UI báo giám đốc."""
        ...

    def answer(self, qid: str, text: str) -> str:
        """Ghi câu trả lời của giám đốc; trả về dòng log."""
        ...

    def new_ticket(self, title: str | None = None, description: str = "",
                   auto: bool = False, scope: tuple[str, ...] = ("be",)) -> Ticket:
        """Giám đốc giao việc. `auto=True`: bộ điều phối tự chạy ticket qua các stage."""
        ...
