"""MCP server "office": tool để agent Claude Code báo cáo và hỏi giám đốc.

Chạy qua stdio: `agents-office mcp`. Agent/ticket/log lấy từ biến môi trường do
`agents-office launch` đặt (AGENTS_OFFICE_AGENT, AGENTS_OFFICE_TICKET, AGENTS_OFFICE_EVENTS).
"""

from __future__ import annotations

import os
from pathlib import Path

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from agents_office import events
from agents_office.hooks import ENV_AGENT, ENV_STAGE, ENV_TICKET

POLL_SECONDS = 0.5

INSTRUCTIONS = """\
Văn phòng AI Agents: giám đốc theo dõi bạn trên một bảng điều khiển.
- report_progress khi bắt đầu một phần việc lớn.
- Code không rõ chủ ý (bug hay cố ý, spec mâu thuẫn code…): KHÔNG tự đoán, gọi ask_director.
- Xong việc: report_done. Role QC: report_qc với PASS/FAIL và evidence.
"""


def _ctx() -> tuple[Path, str, str]:
    agent, ticket = os.environ.get(ENV_AGENT), os.environ.get(ENV_TICKET)
    if not agent or not ticket:
        raise ToolError(f"thiếu biến môi trường {ENV_AGENT}/{ENV_TICKET}; "
                           "hãy mở phiên bằng `agents-office launch`")
    return events.default_path(), agent, ticket


def _stage() -> dict[str, str]:
    stage = os.environ.get(ENV_STAGE)
    return {"stage": stage} if stage else {}


async def _wait(path: Path, qid: str, timeout: float | None) -> str | None:
    reader = events.EventReader(path)
    deadline = None if timeout is None else anyio.current_time() + timeout
    while True:
        for e in reader.read_new():
            if isinstance(e, dict) and e.get("type") == "question_answered" \
                    and e.get("question") == qid:
                return str(e.get("answer"))
        if deadline is not None and anyio.current_time() >= deadline:
            return None
        await anyio.sleep(POLL_SECONDS)


def build_server() -> MCPServer:
    server = MCPServer("office", instructions=INSTRUCTIONS)

    @server.tool()
    async def ask_director(location: str, issue: str, options: list[str], topic: str,
                           snippet: str = "", suggested: int = 0,
                           blocking: bool = True) -> str:
        """Hỏi giám đốc khi logic code nhập nhằng thay vì tự đoán.

        location: "file:line". snippet: đoạn code liên quan (ngắn). issue: chỗ nhập nhằng,
        nêu rõ code đang làm gì và vì sao không chắc. options: 2-4 phương án cụ thể.
        suggested: index phương án bạn đề xuất. topic: khóa ngắn snake_case, ổn định cho
        cùng một điểm nhập nhằng (vd "fee_boundary"); nếu ticket đã có quyết định cùng topic
        thì nhận lại ngay quyết định đó.
        blocking=true: chờ tới khi có câu trả lời rồi mới trả về.
        blocking=false: trả về ngay id câu hỏi; làm tiếp phần độc lập, rồi gọi check_answer
        trước khi động vào phần phụ thuộc. Không được kết thúc khi câu hỏi chưa có trả lời.
        """
        path, agent, ticket = _ctx()
        if len(options) < 2:
            return "Cần ít nhất 2 phương án trong options."
        res = events.ask(path, ticket=ticket, agent=agent, topic=topic, location=location,
                         issue=issue, options=options, snippet=snippet,
                         suggested=suggested if 0 <= suggested < len(options) else 0,
                         blocking=blocking, wait=False)
        if res.reused:
            return f"Quyết định đã chốt ({res.question}): {res.answer}"
        if not blocking:
            return (f"Đã gửi câu hỏi {res.question}. Làm tiếp phần độc lập; gọi "
                    f"check_answer(question=\"{res.question}\") trước khi làm phần phụ thuộc.")
        answer = await _wait(path, res.question, timeout=None)
        return f"Giám đốc trả lời {res.question}: {answer}"

    @server.tool()
    async def check_answer(question: str, wait_seconds: float = 0) -> str:
        """Xem câu hỏi (id từ ask_director) đã có trả lời chưa; có thể chờ thêm wait_seconds."""
        path, _, _ = _ctx()
        answer = events.find_answer(path, question)
        if answer is None and wait_seconds > 0:
            answer = await _wait(path, question, timeout=wait_seconds)
        return (f"Giám đốc trả lời {question}: {answer}" if answer is not None
                else f"{question}: chưa có câu trả lời.")

    @server.tool()
    def report_progress(task: str, progress: int | None = None,
                        need: int | None = None) -> str:
        """Báo đang làm gì (ngắn, hiện trên bàn làm việc). progress/need: tiến độ stage."""
        path, agent, ticket = _ctx()
        events.append_event(path, "agent_status", by=agent, agent=agent, status="working",
                            task=task[:80], ticket=ticket)
        if progress is not None:
            events.append_event(path, "stage_progress", by=agent, ticket=ticket,
                                progress=progress, **({"need": need} if need else {}))
        return "ok"

    @server.tool()
    def report_done(summary: str) -> str:
        """Báo đã xong phần việc của mình, kèm tóm tắt (commit SHA, kết quả test…)."""
        path, agent, ticket = _ctx()
        events.append_event(path, "handoff", by=agent, ticket=ticket, agent=agent,
                            summary=summary, **_stage())
        events.append_event(path, "agent_status", by=agent, agent=agent, status="done",
                            task="Xong", ticket=ticket)
        return "ok"

    @server.tool()
    def report_qc(result: str, evidence: str) -> str:
        """Kết luận QC/review: result là PASS hoặc FAIL; evidence là bằng chứng ngắn gọn.

        FAIL: ticket quay lại bước code, evidence được chuyển cho DEV để sửa, nên ghi rõ
        lỗi gì, ở đâu (file:line), cách tái hiện."""
        path, agent, ticket = _ctx()
        result = result.strip().upper()
        if result not in ("PASS", "FAIL"):
            return "result phải là PASS hoặc FAIL."
        events.append_event(path, "qc_result", by=agent, ticket=ticket, result=result)
        events.append_event(path, "handoff", by=agent, ticket=ticket, agent=agent,
                            summary=f"QC {result}: {evidence}", kind=f"qc_{result.lower()}",
                            **_stage())
        return "ok"

    return server


def main() -> None:
    build_server().run("stdio")
