# AI Agents Office

TUI mô phỏng một "văn phòng" AI agents (ý tưởng từ Uncanny Office). Mỗi nhân viên
ngồi một bàn, gắn nhãn theo role, trạng thái thay đổi theo workflow ticket.
Có hai nguồn dữ liệu: **giả lập** (mặc định) và **event log JSONL** do agent thật ghi
(xem [docs/events.md](docs/events.md)).

## Chạy

```bash
uv run agents-office        # tòa nhà: mỗi tầng là một office (hoặc: uv run python -m agents_office)
uv run agents-office --demo # vào thẳng một office dữ liệu giả lập
uv run agents-office --events [PATH]   # vào thẳng office đọc event log, mặc định .office/events.jsonl
uv run agents-office building add PATH --project "mô tả"   # thêm một office thành tầng mới
uv run agents-office roster [--init]    # xem đội hình / tạo .office/roster.toml mẫu
uv run agents-office ticket "tiêu đề" -d "mô tả" --auto --office KEY   # giao việc không qua UI
uv run agents-office dispatch [--office KEY]   # bộ điều phối không cần TUI
uv run pytest               # test logic simulator + UI (Textual pilot)
```

## Tòa nhà

Mỗi bộ service có workflow riêng là một **office**, và mỗi office là một tầng của tòa nhà.
Office giữ event log và đội hình riêng trong thư mục của nó (`<path>/.office/`), không dùng chung gì
với office khác. Tòa nhà chỉ đọc các log đó để hiện tổng quan và gom câu hỏi về một hộp thư.

```bash
agents-office building add ~/work/cd-host-suite --name CD_NOVA_AI \
  --project "Tiền gửi có kỳ hạn: API .NET + web Angular"
agents-office building add . --project "Chính tool này: TUI Python/Textual"
agents-office building                  # liệt kê các tầng
agents-office launch dev1 --office ai-agents-office   # mở phiên agent của office đó
```

Danh sách tầng lưu ở `~/.config/agents-office/building.toml` (đổi bằng `$AGENTS_OFFICE_BUILDING`
hoặc `--building`). Sửa tay file này rồi bấm `r` trong UI để tải lại. Tòa nhà chưa có office nào
thì hiện một phòng mẫu chạy giả lập.

| Phím ở tòa nhà | Tác dụng |
| --- | --- |
| ↑ / ↓ (j / k), Tab | Chọn tầng; bên phải hiện dự án, thư mục, workflow, nhân sự, lệnh mở phiên |
| Enter / click đúp | Vào phòng (office) của tầng đó |
| ? | Trả lời câu hỏi đang chờ (ưu tiên tầng đang chọn) |
| a | Thêm văn phòng: hỏi repo/Jira/CI-CD…, dò công cụ, hình thành workflow ([docs/office-setup.md](docs/office-setup.md)) |
| e | Sửa thiết lập của tầng đang chọn |
| Enter trong hộp thư | Trả lời đúng câu hỏi đó |
| r | Tải lại `building.toml` |
| q | Thoát |

| Phím trong office | Tác dụng |
| --- | --- |
| Esc / b | Về tòa nhà (khi vào từ tòa nhà) |
| Tab / Shift+Tab / click | Chọn nhân viên, xem chi tiết |
| ? | Trả lời câu hỏi đang chờ (của nhân viên đang chọn, hoặc câu cũ nhất) |
| Enter / click bàn đang giơ tay | Mở câu hỏi của nhân viên đó |
| Chọn dòng trong bảng Ticket | Xem chi tiết ticket, câu hỏi đang chờ và quyết định đã chốt |
| Space | Tạm dừng / chạy giả lập |
| n | Giao việc: tiêu đề, mô tả, phạm vi, bật/tắt tự điều phối ([docs/dispatch.md](docs/dispatch.md)) |
| r | Chạy lại ticket đang BLOCKED (chọn trong bảng Ticket) |
| + / - | Tăng / giảm tốc độ |
| q | Thoát |

## Roles (theo workflow CD_NOVA_AI)

| Nhãn | Role | Stage |
| --- | --- | --- |
| LEAD | Điều phối, chốt contract, tích hợp | Tiếp nhận, Tích hợp |
| ANALYST | Tái hiện, tìm nguyên nhân | Phân tích |
| INDEX | GitNexus / CodeGraph | Phân tích |
| DBA | DB read-only | Phân tích |
| BE / FE | Sửa code trong worktree riêng (theo phạm vi ticket) | Build |
| QC | Test độc lập, PASS/FAIL/BLOCKED (FAIL > 2 vòng → BLOCKED) | QC |
| RELEASE | MR → dev → test, CI/CD | Release |
| JIRA | Comment + evidence | Jira |
| CLEAN | Dọn worktree/branch | Dọn dẹp |

## Hỏi giám đốc khi logic code nhập nhằng

Khi ANALYST, BE, FE hoặc QC gặp đoạn code không rõ chủ ý người viết, nhân viên sẽ:

1. Chuyển trạng thái **Cần hỏi**: giơ tay `( o_o)/?`, viền bàn nhấp nháy, header hiện `❓ N câu hỏi`, có popup và tiếng bíp.
2. **Tiếp tục phần độc lập** trong lúc chờ. Nếu câu hỏi chặn mọi việc còn lại, nhân viên dừng hẳn.
   Stage không được đóng khi còn câu hỏi chưa trả lời, và nhân viên không tự đoán để chạy tiếp.
3. Câu hỏi gồm vị trí `file:line`, đoạn code, chỗ nhập nhằng, các phương án kèm đề xuất của nhân viên,
   và lựa chọn "Trả lời khác…" để giám đốc gõ tự do. Esc để trả lời sau.
4. Câu trả lời được lưu thành **quyết định** của ticket. Nhân viên khác gặp cùng điểm nhập nhằng
   (cùng `topic`, ví dụ QC viết test biên) sẽ dùng lại quyết định đó thay vì hỏi lại.
5. Câu hỏi chờ lâu thì nhân viên nhắc lại trong log.

Các mẫu câu hỏi giả lập nằm trong `questions.py`.

## Loading tips

Lúc chờ, app hiện một mẹo ngẫu nhiên về cách dùng agents-office:

- màn hình thêm/sửa office: dòng `💡 …` dưới "Đang dò công cụ…", tự mất khi dò xong hoặc lỗi;
- mở tòa nhà: một thông báo "💡 Mẹo".

Tips nằm ở `src/agents_office/tips.txt` (UTF-8, mỗi dòng một tip, bỏ dòng trống và dòng bắt đầu
bằng `#`). Thêm/sửa tip chỉ cần sửa file này. `tips.py` có `load_tips()` và `random_tip()`;
file thiếu hoặc đọc lỗi thì không hiện tip, không báo lỗi.

## Usage Claude (cửa sổ 5 giờ + giới hạn tuần)

Panel "Usage Claude" nằm ở đầu cột phải của cả tòa nhà lẫn từng office:

```
5h    ████░░░░░░   42%  reset 14:30
Tuần  ██░░░░░░░░   18%  reset T2 09:00
                          cập nhật 14:02   (subtitle ở viền dưới)
```

Thanh xanh dưới 70%, vàng 70–89%, đỏ từ 90%. Giờ reset tính theo giờ máy. Khi giờ reset đã qua,
dòng đó hiện `đã reset`. Panel tự đọc lại file mỗi 30 giây.

Snapshot nằm ở `~/.config/agents-office/usage.json` (đổi bằng `$AGENTS_OFFICE_USAGE`); xem nhanh
bằng `agents-office usage`. Tool không đọc credential và không gọi API nào. Có hai nguồn ghi:

- **Phiên agent do bộ điều phối chạy** (`claude --print`): bộ điều phối thêm
  `--output-format stream-json --verbose`, và `run-agent` đọc từng sự kiện; sự kiện
  `rate_limit_event` (`rate_limit_info.unifiedWindows.five_hour`/`.seven_day`, mỗi cái có
  `utilization` là tỉ lệ 0..1 và `resetsAt`; thiếu thì dùng `rateLimitType` + `utilization` cấp
  trên) được gộp vào `usage.json` (có khóa file khi nhiều agent chạy song song). File `.office/runs/<ticket>/*.log` vẫn là bản dễ đọc (text của agent,
  `→ Tool …`, lỗi tool, dòng `[kết thúc]`), không phải JSON thô. `agents-office launch -p` trên
  terminal giữ output text như cũ.
- **Phiên interactive**: lệnh statusLine `agents-office statusline` đọc `rate_limits.five_hour` /
  `seven_day` từ JSON Claude Code đưa vào. Phiên mở bằng `agents-office launch` đã có sẵn
  statusLine này (statusLine qua `--settings` được ưu tiên hơn statusline toàn cục, nên
  statusline riêng của bạn sẽ không hiện trong các phiên này). Muốn mọi phiên interactive trên
  máy cập nhật panel:

  ```
  agents-office usage --install-statusline          # gắn vào ~/.claude/settings.json
  agents-office usage --install-statusline --force  # thay statusLine đang có
  ```

  Lệnh giữ nguyên các khóa khác trong settings, không ghi đè statusLine khác nếu thiếu `--force`,
  và không đụng tới file JSON hỏng.

Panel ghi `cập nhật HH:MM`; khi dữ liệu cũ hơn 15 phút (không agent nào chạy) thì chuyển màu mờ,
subtitle thành `cũ · HH:MM`. Chưa có file thì panel hiện 2 dòng mờ hướng dẫn cách có dữ liệu.

## Số liệu hiệu quả từng phiên

`agents-office metrics` đo từng phiên làm việc của agent, gom theo office và cộng cho cả tòa
nhà (mọi office trong `building.toml`, cộng office ở thư mục hiện tại nếu chưa có trong đó):

```bash
agents-office metrics                    # mỗi office nhóm theo agent + khối toàn tòa nhà
agents-office metrics --by stage         # office | agent | stage | ticket | day | session
agents-office metrics --office ai-agents-office --days 7
agents-office metrics --json             # cho script/dashboard
```

| Chỉ số | Ý nghĩa |
| --- | --- |
| chi phí, $/phiên | USD theo giá API do chính Claude Code tính (`cost-state` cuối transcript). `*` nghĩa là có phiên chưa có số (đang chạy hoặc bị kill) |
| token, cache | Tổng token, tỉ lệ đọc từ cache (cao = rẻ) |
| khởi đầu | Context của lần gọi API đầu: system prompt, tool, MCP. Phiên gọn làm số này giảm |
| tool, lỗi, từ chối | Số lần gọi tool, tỉ lệ lỗi, số lần bị chặn quyền. Dòng "bị chặn nhiều nhất" cho biết lệnh nào nên thêm vào `extra_tools` hoặc nên viết lại |
| thời gian, ±dòng | Tổng thời gian phiên, số dòng code thêm/xóa |
| ticket xong, $/ticket xong | Ticket đã xong trên tổng số, chi phí trung bình cho mỗi ticket xong |
| QC đạt lần đầu, trả lại, câu hỏi | Chất lượng: QC PASS ngay lần đầu, số lần bị trả về stage trước, số câu hỏi giám đốc |

Hook `SessionStart`/`SessionEnd` ghi event `session` để nối phiên Claude Code với agent, ticket
và stage. Số liệu đọc từ transcript trong `~/.claude/projects/` (`$CLAUDE_CONFIG_DIR`), nên lệnh
chỉ đọc chứ không ghi gì. Lượt chạy của bộ điều phối từ trước khi có event này được dò lại từ
`.office/runs/` theo thư mục làm việc và giờ bắt đầu. Transcript đã bị xóa thì phiên đó vẫn được
đếm nhưng không có token/chi phí.

## Cấu trúc

```
src/agents_office/
  models.py     # Role, Agent, Ticket, Status, Stage, Question
  questions.py  # mẫu điểm nhập nhằng theo role (giả lập)
  roster.py     # Roster: role, nhân sự, phòng, pipeline; mặc định CD_NOVA_AI, đọc được từ TOML
  roster_template.toml  # mẫu đội hình cho repo Python (agents-office roster --init)
  source.py     # OfficeSource: interface duy nhất UI dùng để đọc/ghi trạng thái văn phòng
  simulator.py  # SimulatedOffice: cài đặt OfficeSource bằng dữ liệu giả lập
  events.py     # EventLogOffice: cài đặt OfficeSource từ event log; ghi/đọc/chờ câu trả lời
  building.py   # tòa nhà: danh sách office (building.toml), mỗi office một log + đội hình
  building_app.py  # màn hình tòa nhà: các tầng, hộp thư câu hỏi chung, vào phòng
  building.tcss # style tòa nhà
  setup_screen.py  # màn hình hỏi khi thêm/sửa văn phòng (phím a / e)
  office_setup.py  # câu trả lời → office.toml, token (secrets.toml), roster, OFFICE.md
  discovery.py  # dò CLI, MCP server, skill trên máy
  dispatch.py   # bộ điều phối: agent rảnh tự nhận ticket, chạy nền từng stage, FAIL thì quay lại
  worktree.py   # worktree git riêng cho từng ticket
  cli.py        # agents-office [--demo|--events] | building | emit | ask | answer | launch | …
  hooks.py      # hook Claude Code → agent_status
  mcp_server.py # MCP server "office": ask_director, check_answer, report_*
  launch.py     # mở phiên Claude Code dưới danh nghĩa một nhân viên
  usage.py      # usage Claude 5h/tuần: parse statusLine / rate_limit_event, ghi/đọc usage.json,
                #   gắn statusLine toàn cục
  widgets.py    # Desk (sprite ASCII), Room, PipelineBar, UsagePanel, hộp câu hỏi, chi tiết agent/ticket
  app.py        # OfficeScreen (một văn phòng) + app chạy riêng một office
  office.tcss   # style

tests/
  test_simulator.py  # pipeline, QC FAIL/BLOCKED, câu hỏi chặn/không chặn, dùng lại quyết định
  test_app.py        # UI: trả lời qua modal, Esc để sau, tạo ticket
  test_events.py     # event log: replay, đọc tăng dần, event hỏng, kênh trả lời, CLI
  test_claude_integration.py  # hook, MCP server (client in-process), launch
  test_roster_session.py      # đội hình TOML, ticket theo phiên, lexer theo đuôi file
  test_building.py   # building.toml, CLI building, launch --office, màn hình tòa nhà
  test_office_setup.py  # dò công cụ, token, sinh workflow/prompt, launch, form thiết lập
  test_dispatch.py   # mô tả ticket vào prompt, điều phối hết workflow (claude giả), worktree
  test_usage.py      # usage 5h/tuần: parse, usage.json, CLI statusline, panel ở 80x24 / 160x48
  test_usage_stream.py  # usage từ stream-json của run-agent, merge, usage --install-statusline
  fixtures/stream_json_sample.jsonl  # mẫu stream-json TỔNG HỢP (chưa phải mẫu thật)
```

## Nối agent thật

Cách nhanh nhất: vào phòng, bấm `n`, ghi yêu cầu và bật "tự điều phối". Agent rảnh tự nhận,
chạy lần lượt các bước của workflow trong worktree riêng của ticket, không cần Jira.
Chi tiết: [docs/dispatch.md](docs/dispatch.md).

Mở một nhân viên là phiên Claude Code thật: `agents-office launch a5 [--ticket HDBCD-1201]`
(không có `--ticket` thì tự tạo ticket theo phiên) (hook + MCP `ask_director` + prompt theo role). Hướng dẫn: [docs/claude-code.md](docs/claude-code.md).

Agent/hook ghi event bằng `agents-office emit …`, hỏi giám đốc bằng `agents-office ask …`
(chờ và nhận câu trả lời qua stdout), UI chạy với `--events`. Đặc tả: [docs/events.md](docs/events.md).
Nguồn dữ liệu khác (socket, DB…) chỉ cần cài đặt `OfficeSource` rồi truyền vào
`AgentsOfficeApp(office=...)`.
