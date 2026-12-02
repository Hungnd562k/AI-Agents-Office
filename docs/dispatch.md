# Giao việc và bộ điều phối

Giao việc không cần Jira: vào phòng của office, bấm `n`, ghi **tiêu đề** và **mô tả** (yêu cầu,
acceptance criteria, link…), bật **Tự điều phối** rồi bấm Enter hoặc Ctrl+S. Không qua UI thì dùng:

```bash
agents-office ticket "Thêm API tất toán trước hạn" -d "Lãi tính theo không kỳ hạn…" --auto --office nova
```

## Bộ điều phối làm gì

Tòa nhà (`agents-office`) chạy nền một bộ điều phối cho mỗi office. Không mở TUI thì chạy
`agents-office dispatch` (mọi office) hoặc `agents-office dispatch --office nova`.

Mỗi 2 giây, với từng ticket bật tự điều phối:

1. **Ticket đang chờ ở bước S:** mỗi role của S cần một agent rảnh. Đủ người thì giao, rồi chạy
   nền mỗi agent một phiên `claude -p` trong thư mục làm việc của ticket. Thiếu người thì chờ.
   Số phiên chạy song song không giới hạn: agent nào rảnh là nhận việc.
2. **Khi mọi phiên của bước S đã thoát:**
   - có phiên lỗi (mã thoát khác 0): ticket **BLOCKED**, lý do kèm đường dẫn log;
   - Review/QC kết luận **FAIL**: ticket quay lại bước Code, DEV nhận evidence FAIL để sửa.
     Quá 3 vòng thì BLOCKED;
   - còn lại: sang bước kế tiếp. Xong bước cuối thì ticket hoàn tất.

Bước sau biết bước trước đã làm gì nhờ **bàn giao**. Mỗi agent gọi `report_done(summary)`, hoặc
`report_qc` nếu là QC/review. Lần chạy sau, prompt của agent có phần `# Ticket …` gồm yêu cầu,
các quyết định giám đốc đã chốt và mọi bàn giao trước đó.

Agent vẫn hỏi giám đốc khi code nhập nhằng. Câu hỏi hiện ở hộp thư tòa nhà, và phiên của agent
đó chờ tới khi bạn trả lời. Deploy prod vẫn phải hỏi giám đốc như đã cấu hình trong workflow.

Ticket BLOCKED: xem lý do trong chi tiết ticket, xử lý, rồi chọn ticket đó và bấm `r` để chạy
lại từ bước đang dừng.

## Hai giới hạn cần biết

**Mỗi ticket làm ở đâu (`isolation`).** Hai ticket chạy cùng lúc trên cùng một thư mục sẽ sửa đè
file, đổi nhánh của nhau. Mặc định (`worktree`) mỗi ticket có một bản checkout riêng (git
worktree) ở `~/.local/share/agents-office/worktrees/<office>/<ticket>`, nhánh
`<tiền tố><ticket>` (mặc định `agent/DIR-xxxx`), tạo từ nhánh chính. Office gồm nhiều repo con
thì mỗi repo con có một worktree, xếp cạnh nhau như cấu trúc gốc. Repo chính và các ticket khác
không bị đụng tới. Ticket xong vẫn giữ worktree và nhánh để tạo MR. Chọn `none` thì mọi ticket
dùng chung thư mục office.

Nếu prompt chung ghi vào `CLAUDE.md` thay vì `.office/OFFICE.md`, cần commit phần đó thì worktree
mới có.

**Agent chạy nền được làm gì (`permission_mode`, `allowed_tools`).** Phiên `claude -p` không có
ai bấm duyệt, nên lệnh ngoài danh sách cho phép sẽ bị từ chối. Agent ghi lệnh bị từ chối vào
bàn giao để bạn thấy. Khi thiết lập office (`a`/`e`), danh sách được chọn ở **panel công cụ**:
panel liệt kê tool của Claude Code, lệnh shell (lệnh an toàn, lệnh build/test, mọi CLI dò được) và
MCP server đang dùng được; các mục gợi ý được tích sẵn. Gợi ý gồm:

- đọc và sửa file trong thư mục làm việc, các lệnh `git`, `ls`, `cat`, `grep`, `rg`…;
- lệnh build và test đã khai, ví dụ `dotnet`, `npm`;
- `glab`/`gh` theo nơi đặt repo, client DB nếu có khai database;
- MCP chỉ mục code, tài liệu, GitLab/GitHub, Jira (nếu bật), DB (nếu bật).

Gợi ý **không** gồm `docker`, `kubectl`, trình duyệt hay Google Drive: các mục này hiện trên panel
nhưng chưa tích, muốn cho phép thì tích. Sửa office (`e`) giữ nguyên dấu tích đã lưu; mục đã lưu mà
máy không còn dò thấy vẫn hiện (đã tích). Mục không có trên panel thì gõ vào ô "Quyền thêm"
(`extra_tools`), ví dụ `Bash(make:*)`; mục này luôn được cộng vào `allowed_tools`.

Các chế độ quyền:

| Chế độ | Ý nghĩa |
| --- | --- |
| `acceptEdits` (mặc định) | Sửa file thoải mái, lệnh shell/MCP chỉ trong danh sách trên |
| `auto` | Claude tự phân loại lệnh an toàn hay không |
| `bypassPermissions` | Không chặn gì. Chỉ dùng trong máy ảo hoặc container |

## Phiên gọn: đỡ tốn usage

Mỗi lượt của agent gửi lại toàn bộ context. Phần khởi đầu của phiên (system prompt, mô tả tool,
MCP server, skill, plugin) vì vậy bị tính lại ở mọi lượt. Nếu phiên kế thừa hết cấu hình
Claude Code của bạn (connector claude.ai, mọi MCP server, plugin), phần này đã khoảng 36k
token trước khi agent làm gì. Bộ điều phối mặc định chạy **phiên gọn** cho mọi office, nên
phần khởi đầu còn khoảng 19k token:

- `--strict-mcp-config`: chỉ nạp MCP `office` cộng các server có trong `allowed_tools`, lấy
  cấu hình từ `~/.claude.json` và `<office>/.mcp.json`. Cấu hình này được ghi vào
  `.office/mcp-servers.json` (quyền 0600) chứ không đưa vào argv. Connector claude.ai
  (Atlassian, Google…) bị tắt.
- `--tools`: chỉ nạp built-in tool có trong `allowed_tools` (cộng `ToolSearch`), không nạp
  Cron, Monitor, Agent, WebSearch…
- `--setting-sources project,local`: bỏ settings người dùng (plugin, hook, statusLine toàn cục).
- `--disallowedTools Bash(claude:*)`: không cho agent chạy `claude` lồng bên trong, vì mỗi
  phiên lồng lại là một phiên mới tốn thêm usage.
- Model theo bước: chỉ bước `build` (role `dev`, `be`, `fe`) dùng `opus`. Kế hoạch (`plan`),
  `merge`, review, test, phân tích… dùng `sonnet`. Stage `plan`/`merge` đặt `sonnet` tường minh
  vì role `lead` mặc định là `opus`.
- Effort mặc định `medium` (`--effort medium`). Để trống (`effort = ""`) thì Claude Code tự chọn,
  khi đó opus suy nghĩ nhiều hơn và tốn output hơn.
- System prompt giống hệt nhau cho mọi agent và mọi bước của office: chỉ gồm `OFFICE.md`, luật
  Bash và quy tắc chung. Phần riêng của agent (tên, vai trò, nhiệm vụ) và nội dung ticket (yêu
  cầu, quyết định, bàn giao) nằm ở đầu prompt của lượt đầu. Lý do: prompt cache chỉ khớp tại
  điểm đánh dấu cache, mà `--append-system-prompt` nằm chung **một** block với system prompt
  của Claude Code, nên khác một ký tự là phải ghi lại cả block (~12k token). Cách này giúp phiên
  sau cùng model, chạy trong vòng 5 phút, đọc lại khoảng 13k token từ cache thay vì ghi mới.
  `agents-office launch` không có prompt (phiên tương tác) vẫn đặt mọi thứ trong system prompt.
- MCP server `office` khai `alwaysLoad: true`: tool `report_*`/`ask_director` nằm sẵn trong
  prompt, không bị hoãn sau ToolSearch, nên mỗi phiên đỡ một lượt chỉ để nạp tool.
- Prompt cache TTL `5m` (`CLAUDE_CODE_PROMPT_CACHE_TTL`). Trên gói subscription, Claude Code mặc
  định dùng `1h`, mà ghi cache 1h đắt hơn. Agent chạy nền gọi API liên tục nên 5m là đủ. Chỉ khi
  agent chờ giám đốc quá 5 phút (`ask_director` blocking) thì lượt sau mới phải ghi lại cache.
- Prompt của agent có thêm quy tắc tiết kiệm token: đọc đúng đoạn cần, lọc output, không thử
  lại lệnh bị từ chối quyền, chờ giám đốc bằng `check_answer(wait_seconds=240)`.
- Prompt giao việc của từng bước (`stage_prompt`) có quy tắc chung `FRUGAL_RULES`: gom tool call
  độc lập vào một lượt, Read có offset/limit, không đọc lại thứ đã có, cả bộ test chạy một lần
  trước commit, sau `report_done` chỉ kết thúc bằng một dòng. `STAGE_RULES` thêm riêng cho
  `plan` (ghi file:dòng, chữ ký hàm để bước code khỏi dò lại), `build` (chỉ đọc đoạn kế hoạch
  chỉ ra) và `merge` (chỉ tự sửa nhận xét vài dòng, việc lớn ghi vào summary).

### Tránh bị chặn quyền

Phiên chạy nền không có ai duyệt lệnh hộ: lệnh ngoài `allowed_tools` bị chặn ngay và mất một
lượt. Bộ điều phối giảm số lần bị chặn bằng các cách sau:

- Thêm vào system prompt (ngay sau `OFFICE.md`, nằm trong phần prompt cache dùng chung) danh sách lệnh Bash được phép và quy tắc viết lệnh: không dùng
  `$X`, `$(…)`, heredoc hay gán biến môi trường đứng trước lệnh; không ghi ra `/tmp`; dùng
  Read/Grep/Glob/Edit thay cho cat/grep/find/sed.
- File tạm của agent để trong `.agent-tmp/` của worktree. Thư mục này được thêm vào
  `info/exclude` của git nên không lẫn vào commit.
- Luôn cho phép thêm các lệnh chỉ đọc: `which readlink realpath stat file basename dirname cut
  tr sort uniq date true test`.
- `agents-office metrics` có dòng "bị chặn nhiều nhất". Lệnh nào hay bị chặn mà an toàn thì thêm
  vào `extra_tools`.

Chỉnh trong `[dispatch]` của `.office/office.toml`:

```toml
[dispatch]
lean = true                      # false: phiên đầy đủ như trước
model = "sonnet"                 # model mặc định cho bước không có trong [dispatch.models]
effort = "medium"                # low | medium | high … ("": mặc định của Claude Code)
skills = true                    # false: --disable-slash-commands (bỏ danh sách skill, ~2.5k
                                 # token mỗi phiên); chỉ tắt khi office không dùng skill nào
setting_sources = "project,local"
disallowed_tools = ["Bash(claude:*)", "Bash(claude)"]
cache_ttl = "5m"                 # "1h": cache sống lâu hơn nhưng ghi đắt hơn; "": để Claude Code tự chọn

[dispatch.models]                # khóa là stage hoặc role; stage được ưu tiên
plan = "sonnet"
merge = "sonnet"
build = "opus"
reviewer = "opus"                # ví dụ: review cũng dùng opus
```

`agents-office launch` gõ tay (phiên của bạn) không bị thu gọn.

## File

| File | Nội dung |
| --- | --- |
| `.office/office.toml` `[dispatch]` | `auto`, `permission_mode`, `isolation`, `extra_tools`, `allowed_tools`, `max_rounds`, phiên gọn (`lean`, `model`, `[dispatch.models]`…) |
| `.office/runs/<ticket>/<bước>-<lần>-<agent>.json` | pid, thư mục, giờ bắt đầu của lượt chạy |
| `….log` / `….exit` | output của phiên claude / mã thoát |
| `.office/mcp-servers.json` | MCP ngoài của phiên gọn (0600, có thể chứa token) |
| `.office/dispatch.lock` | Mỗi office chỉ một bộ điều phối (TUI hoặc `dispatch`) |

Phiên agent chạy tách khỏi TUI: tắt TUI thì agent vẫn làm tiếp. Mở lại thì bộ điều phối đọc
`.office/runs/` và theo dõi tiếp.

Office chưa qua màn thiết lập (không có `office.toml`) vẫn điều phối được, với quyền tối thiểu
(đọc/sửa file, git). Khi đó công tắc tự điều phối mặc định tắt.
