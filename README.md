# AI Agents Office

TUI mô phỏng một "văn phòng" AI agents (ý tưởng từ Uncanny Office). Mỗi nhân viên
ngồi một bàn, gắn nhãn theo role, trạng thái thay đổi theo workflow ticket.
Hiện tại **chỉ là vỏ giao diện + dữ liệu giả lập**, chưa có backend.

## Chạy

```bash
uv run agents-office        # hoặc: uv run python -m agents_office
uv run pytest               # test logic simulator + UI (Textual pilot)
```

| Phím | Tác dụng |
| --- | --- |
| Tab / Shift+Tab / click | Chọn nhân viên, xem chi tiết |
| ? | Trả lời câu hỏi đang chờ (của nhân viên đang chọn, hoặc câu cũ nhất) |
| Enter / click bàn đang giơ tay | Mở câu hỏi của nhân viên đó |
| Chọn dòng trong bảng Ticket | Xem chi tiết ticket, câu hỏi đang chờ và quyết định đã chốt |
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

## Cấu trúc

```
src/agents_office/
  models.py     # Role, Agent, Ticket, Status, Stage, Question
  questions.py  # mẫu điểm nhập nhằng theo role (giả lập)
  roster.py     # danh sách role, nhân sự, phòng, pipeline — sửa ở đây để đổi đội hình
  source.py     # OfficeSource: interface duy nhất UI dùng để đọc/ghi trạng thái văn phòng
  simulator.py  # SimulatedOffice: cài đặt OfficeSource bằng dữ liệu giả lập
  widgets.py    # Desk (sprite ASCII), Room, PipelineBar, hộp câu hỏi, chi tiết agent/ticket
  app.py        # Textual App, layout, phím tắt
  office.tcss   # style

tests/
  test_simulator.py  # pipeline, QC FAIL/BLOCKED, câu hỏi chặn/không chặn, dùng lại quyết định
  test_app.py        # UI: trả lời qua modal, Esc để sau, tạo ticket
```

Khi nối backend thật: viết một class cài đặt `OfficeSource` (ví dụ đọc event log/socket)
rồi truyền vào `AgentsOfficeApp(office=...)`. App không cần sửa.
