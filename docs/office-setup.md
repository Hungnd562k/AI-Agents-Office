# Thiết lập văn phòng (phím `a` ở tòa nhà)

Bấm `a` ở tòa nhà để thêm văn phòng, hoặc chọn một tầng rồi bấm `e` để sửa. Màn hình hỏi các câu
dưới đây; mục *(tùy chọn)* bỏ qua được. `Ctrl+S` để hình thành workflow.

| # | Câu hỏi | Ghi chú |
| --- | --- | --- |
| 1 | Thư mục gốc, tên, key, **văn phòng làm dự án gì** | Mặc định là thư mục đang đứng khi mở `agents-office` |
| 2 | Repositories *(tùy chọn)*: URI + PAT + ghi chú (BE/FE…) | Điền sẵn từ `git remote` (đã gỡ `user:token@` khỏi URL) |
| 3 | Jira *(tùy chọn)*: URL, project key, email/user, PAT | |
| 4 | CI/CD *(tùy chọn)*: nền tảng, URL pipeline, các môi trường, prod có cần duyệt, PAT | |
| 5 | **Đề xuất thêm**: stack, lệnh build/test, nhánh chính, tiền tố nhánh agent, số DEV, link tài liệu nghiệp vụ, database được đọc | Stack và lệnh build/test được dò sẵn từ `pyproject.toml`, `package.json`, `*.csproj`… |
| 6 | Agent chạy nền: việc mới mặc định tự điều phối, chế độ quyền, mỗi ticket một worktree hay dùng chung, **panel tích chọn công cụ** (tool của Claude Code / lệnh shell / MCP server), quyền thêm tự gõ | Thêm office: tích sẵn theo gợi ý từ stack, lệnh build/test, repo, Jira, DB. Sửa office: tích theo `allowed_tools` đã lưu. Nút "↺ Tích theo gợi ý" đặt lại theo câu trả lời hiện tại. Bỏ hết dấu tích thì báo lỗi. Xem [dispatch.md](dispatch.md) |
| 7 | Kết quả: ghi prompt vào `.office/OFFICE.md` hay `CLAUDE.md`; có ghi đè đội hình; có chạy `claude mcp list` | |

Ô PAT nhận token, hoặc `$TEN_BIEN` để lấy từ biến môi trường lúc chạy (không lưu token).
Khi sửa, ô PAT để trống nghĩa là giữ token đã lưu.

## Submit làm gì

1. **Dò công cụ trên máy** (chạy nền ngay khi mở màn hình để nạp panel công cụ; nút "↻ Dò lại
   thư mục" dò lại. Submit dùng lại kết quả này nếu thư mục và lựa chọn `claude mcp list` không
   đổi, ngược lại dò lại):
   - CLI có trên PATH (git, glab, gh, dotnet, kubectl, psql…);
   - MCP server lấy từ `claude mcp list` (gồm cả connector claude.ai), `~/.claude.json` và `<path>/.mcp.json`;
   - skill trong `~/.claude/skills` và `<path>/.claude/skills`.

   Chỉ lấy tên, loại kết nối và trạng thái, không đọc `env`/đối số của MCP server.
2. **Ghi các file**:

| File | Nội dung |
| --- | --- |
| `<path>/.office/office.toml` | Mọi endpoint và câu trả lời. Token chỉ là tham chiếu `secret:…`/`env:…`. Mục `[dispatch]` có danh sách quyền cho agent chạy nền: các mục đã tích ở panel công cụ cộng `extra_tools` |
| `~/.config/agents-office/secrets.toml` | Token, quyền `600`, nằm ngoài repo |
| `<path>/.office/roster.toml` | Workflow: role, nhân sự, stage. Stage Phân tích / Release / Jira chỉ có khi cần |
| `<path>/.office/OFFICE.md` | Prompt chung: dự án, repo, Jira, CI/CD, workflow, nhiệm vụ từng vai trò kèm công cụ phù hợp, công cụ còn thiếu, quy tắc bảo mật |
| `building.toml` | Thêm tầng mới (hoặc cập nhật tầng cùng thư mục) |

Nếu `roster.toml` là file người dùng tự viết thì không bị ghi đè: workflow mới được ghi vào
`roster.generated.toml`, trừ khi bật "ghi đè". File do lần thiết lập trước sinh ra thì được ghi đè.

## Dùng khi chạy agent

`agents-office launch dev1 --office KEY`:
- **Prompt:** đặt `OFFICE.md` **trước** prompt theo vai trò trong `--append-system-prompt`. Phần
  này giống hệt nhau cho mọi agent của office và được sinh tất định, không chứa thời gian, nên các
  agent dùng chung prompt cache.
- **URL:** truyền vào biến môi trường `OFFICE_JIRA_URL`, `OFFICE_CICD_URL`.
- **Token:** chỉ đưa vào môi trường của tiến trình claude, gồm `OFFICE_REPO_<i>_TOKEN`,
  `OFFICE_JIRA_TOKEN`, `OFFICE_CICD_TOKEN`. Thêm cả `GITLAB_TOKEN`/`GH_TOKEN`/`JIRA_API_TOKEN` nếu
  máy chưa đặt. Token không bao giờ nằm trong argv, MCP config hay output của `--dry-run`
  (hiện `***`).

Chọn ghi vào `CLAUDE.md` thì nội dung nằm giữa `<!-- agents-office:begin -->` và
`<!-- agents-office:end -->`, phần còn lại của file giữ nguyên. Cần commit file để worktree của
agent thấy được.
