# AI Agents Office

TUI mô phỏng một "văn phòng" AI agents (ý tưởng từ Uncanny Office). Mỗi nhân viên
ngồi một bàn, gắn nhãn theo role, trạng thái thay đổi theo workflow ticket.
Hiện tại **chỉ là vỏ giao diện + dữ liệu giả lập**, chưa có backend.

## Chạy

```bash
uv run agents-office        # hoặc: uv run python -m agents_office
```

| Phím | Tác dụng |
| --- | --- |
| Tab / Shift+Tab / click | Chọn nhân viên, xem chi tiết |
| Space | Tạm dừng / chạy giả lập |
| n | Tạo ticket mới (nhập tiêu đề) |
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

## Cấu trúc

```
src/agents_office/
  models.py     # Role, Agent, Ticket, Status, Stage
  roster.py     # danh sách role, nhân sự, phòng, pipeline — sửa ở đây để đổi đội hình
  simulator.py  # Office.tick(): giả lập giao việc/chuyển stage (thay bằng backend thật sau)
  widgets.py    # Desk (sprite ASCII), Room, PipelineBar, AgentDetail
  app.py        # Textual App, layout, phím tắt
  office.tcss   # style
```

Khi nối backend thật: thay `Office` bằng adapter đọc trạng thái agent thật
(ví dụ poll file/socket/event), giữ nguyên interface `agents`, `tickets`, `tick()`.
