# Nối agent Claude Code thật

Mỗi nhân viên trong văn phòng là một phiên Claude Code. `agents-office launch` mở phiên đó
và gắn sẵn ba thứ:

| Thành phần | Làm gì |
| --- | --- |
| **Hook** (`agents-office hook`) | SessionStart, UserPromptSubmit, PreToolUse, Notification, Stop, SessionEnd → `agent_status`. Bàn nhân viên hiện việc đang làm (`Sửa FeeService.cs`, `$ Chạy test`…). |
| **MCP server `office`** (`agents-office mcp`) | Tool cho agent: `ask_director`, `check_answer`, `report_progress`, `report_done`, `report_qc`. |
| **Prompt theo role** | Nhiệm vụ của role (từ `roster.py`) + quy tắc: code nhập nhằng thì hỏi, không đoán. |
| **Prompt của office** | `.office/OFFICE.md` (nếu có, sinh bởi phím `a`) đặt trước prompt theo role; token của office vào môi trường. Xem [office-setup.md](office-setup.md). |

Agent, ticket, file log và đội hình được truyền qua biến môi trường `AGENTS_OFFICE_AGENT`,
`AGENTS_OFFICE_TICKET`, `AGENTS_OFFICE_EVENTS`, `AGENTS_OFFICE_ROSTER`. `MCP_TOOL_TIMEOUT` được đặt 24h để
`ask_director` chờ giám đốc được lâu.

## Dùng nhanh: phát triển chính repo này (không cần ticket)

```bash
uv run agents-office roster --init      # tạo .office/roster.toml: LEAD, DEV×2, REVIEW, TEST
uv run agents-office roster             # xem id nhân viên

# terminal 1: bảng văn phòng
uv run agents-office --events

# terminal 2: agent làm trong worktree riêng (để không làm hỏng chính bộ công cụ đang chạy)
git worktree add ../aao-dev1 -b agent/dev1
uv run agents-office launch dev1 --cwd ../aao-dev1
```

Nếu bộ service đã được thêm vào tòa nhà (`agents-office building add`), dùng
`launch dev1 --office KEY`: event log, đội hình và thư mục làm việc lấy theo office đó, nên chạy
từ thư mục nào cũng được. `--cwd`, `--events`, `--roster` vẫn ghi đè được từng phần.

Không truyền `--ticket` thì `launch` tự tạo một **ticket theo phiên** (`S-dev1-xxxx`, tiêu đề lấy từ
`-p` nếu có), đặt vào stage đầu tiên có role của nhân viên đó, và hook `SessionEnd` tự đóng ticket
khi thoát phiên. Câu hỏi và quyết định trong phiên được gắn vào ticket đó.

Có `--ticket` thì cuối system prompt có thêm phần `# Ticket …`: tiêu đề, mô tả giám đốc ghi lúc
giao việc, các quyết định đã chốt và bàn giao (`report_done`/`report_qc`) của các bước trước.
Phần này đặt sau `OFFICE.md` và prompt theo role nên không làm hỏng tiền tố dùng chung cho cache.
Muốn agent tự chạy hết workflow mà không cần mở từng phiên: xem [dispatch.md](dispatch.md).

## Đội hình

Đội hình được tìm theo thứ tự: `--roster PATH`, biến `AGENTS_OFFICE_ROSTER`, `.office/roster.toml`,
và cuối cùng là đội hình mặc định CD_NOVA_AI trong `roster.py`. Định dạng xem file mẫu
`agents-office roster --init` tạo ra (roles, people, stages, tasks). `launch` truyền đường dẫn
tuyệt đối của file qua `AGENTS_OFFICE_ROSTER` nên `--cwd` sang worktree khác vẫn dùng đúng đội hình.
Giả lập (`agents-office` không có `--events`) luôn dùng đội hình mặc định.

## Chạy thử với ticket cụ thể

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

Danh sách id nhân viên: `agents-office roster`.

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
