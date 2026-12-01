# Nối agent Claude Code thật

Mỗi nhân viên trong văn phòng là một phiên Claude Code. `agents-office launch` mở phiên đó
và gắn sẵn ba thứ:

| Thành phần | Làm gì |
| --- | --- |
| **Hook** (`agents-office hook`) | SessionStart, UserPromptSubmit, PreToolUse, Notification, Stop, SessionEnd → `agent_status`. Bàn nhân viên hiện việc đang làm (`Sửa FeeService.cs`, `$ Chạy test`…). |
| **MCP server `office`** (`agents-office mcp`) | Tool cho agent: `ask_director`, `check_answer`, `report_progress`, `report_done`, `report_qc`. |
| **Prompt theo role** | Nhiệm vụ của role (từ `roster.py`) + quy tắc: code nhập nhằng thì hỏi, không đoán. |

Agent, ticket và file log được truyền qua biến môi trường `AGENTS_OFFICE_AGENT`,
`AGENTS_OFFICE_TICKET`, `AGENTS_OFFICE_EVENTS`. `MCP_TOOL_TIMEOUT` được đặt 24h để
`ask_director` chờ giám đốc được lâu.

## Chạy thử

```bash
export AGENTS_OFFICE_EVENTS=$PWD/.office/events.jsonl

# 1. Mở UI ở một terminal
uv run agents-office --events

# 2. Tạo ticket và giao stage (sau này bộ điều phối sẽ làm việc này)
uv run agents-office emit ticket_created ticket=HDBCD-1201 title="Sai phí kỳ hạn 12 tháng"
uv run agents-office emit stage_started ticket=HDBCD-1201 stage=build 'assignees=["a5"]'

# 3. Mở phiên Claude dưới danh nghĩa nhân viên a5 (BE), trong worktree của ticket
uv run agents-office launch a5 --ticket HDBCD-1201 --cwd ../cd-host-suite-HDBCD-1201
#    không tương tác:  ... -p "Sửa theo ticket HDBCD-1201"
#    thêm đối số cho claude sau --:  ... -- --model sonnet --permission-mode acceptEdits
#    xem lệnh sẽ chạy:  ... --dry-run
```

Danh sách id nhân viên: chạy `launch` với một id sai, lệnh sẽ in ra cả đội hình.

## Hỏi giám đốc

- `ask_director(blocking=true)` (mặc định): tool chặn tới khi giám đốc trả lời trong UI
  (phím `?`) hoặc bằng `agents-office answer QID "…"`, rồi trả câu trả lời cho agent.
- `blocking=false`: trả về id ngay; agent làm phần độc lập rồi gọi `check_answer`.
  Trong lúc đó bàn vẫn giơ tay dù hook báo đang làm việc.
- Nếu ticket đã có quyết định cho cùng `topic`, tool trả lại quyết định đó và ghi
  `decision_reused`, không hỏi lại.

## Lưu ý

- Hook chỉ chạy khi có `AGENTS_OFFICE_AGENT`, nên cài hook toàn cục cũng vô hại. Hook luôn
  thoát mã 0, lỗi chỉ in ra stderr.
- Tool `mcp__office__*` được cho phép sẵn qua `--allowedTools`. Quyền cho các tool khác
  (Edit, Bash…) vẫn theo cấu hình Claude Code của bạn.
- Hook PreToolUse chạy trước **mỗi** lần gọi tool, nên log có thể dài. File log chỉ ghi
  thêm, có thể xoá hoặc đổi tên khi muốn bắt đầu lại.
- Chưa có: bộ điều phối tự giao stage/tạo worktree/mở phiên theo pipeline. Hiện việc
  giao stage làm bằng `emit stage_started` hoặc do agent LEAD tự gọi CLI.
