# Event log — đặc tả v1

Agent, hook và giám đốc ghi chung một file **JSONL chỉ ghi thêm vào cuối**. UI
(`EventLogOffice`) đọc lại file từ đầu để dựng trạng thái, sau đó mỗi nhịp đọc tiếp
phần mới. Không có tiến trình server nào. File chính là nguồn sự thật, nên trạng thái
được giữ lại sau khi tắt và mở lại app.

- Đường dẫn: `--events PATH`, hoặc biến môi trường `AGENTS_OFFICE_EVENTS`, mặc định `.office/events.jsonl`.
- Mỗi dòng là một object JSON, UTF-8. Ghi bằng `append_event()` hoặc `agents-office emit`:
  có `flock` nên nhiều tiến trình ghi cùng lúc không xen dòng.
- Dòng chưa có `\n` (đang ghi dở) được để lại, đọc ở nhịp sau.
- Event hỏng (JSON sai, thiếu field, ticket/agent không tồn tại, `v` mới hơn app) **bị bỏ
  qua và báo ⚠ trong log**, không làm app dừng.

## Field chung

| Field | Ý nghĩa |
| --- | --- |
| `v` | Phiên bản định dạng, hiện là `1` |
| `ts` | ISO 8601, giờ local |
| `type` | Loại event (bảng dưới) |
| `by` | Ai ghi: agent id, `director`, `system`, tên hook… |

## Loại event

Agent id và stage lấy theo đội hình đang dùng (`agents-office roster` để xem). Đội hình mặc định
(CD_NOVA_AI) có id `a0`, `a1`… và stage `intake, analyze, build, integrate, qc, release, report, cleanup`.

| `type` | Field bắt buộc | Field tùy chọn | Tác dụng |
| --- | --- | --- | --- |
| `ticket_created` | `ticket`, `title` | `scope` (`["be"]`, `["fe"]`, `["be","fe"]`), `description`, `auto` | Ticket mới, trạng thái chờ. `auto: true`: bộ điều phối tự chạy ticket |
| `stage_started` | `ticket`, `stage` | `assignees`, `need` | Ticket vào stage, giao người; người cũ không còn trong danh sách sẽ về rảnh |
| `stage_progress` | `ticket`, `progress` | `need` | Cập nhật tiến độ |
| `stage_finished` | `ticket` | | Người làm → Xong. Nếu là stage cuối thì ticket hoàn tất, nếu không thì sang stage kế, chờ giao |
| `agent_status` | `agent`, `status` | `task`, `ticket` | `status`: `idle, working, waiting, blocked, done, asking` |
| `question_asked` | `question`, `ticket`, `agent`, `topic`, `location`, `issue`, `options` | `snippet`, `suggested`, `blocking`, `stage` | Agent hỏi giám đốc; agent chuyển sang Cần hỏi |
| `question_answered` | `question`, `answer` | | Chốt quyết định; agent làm tiếp. Trả lời lần hai bị bỏ qua |
| `decision_reused` | `ticket`, `agent`, `question` | | Agent dùng lại quyết định đã có, không hỏi lại |
| `qc_result` | `ticket`, `result` (`PASS`/`FAIL`) | | FAIL tăng số vòng QC✗ |
| `ticket_blocked` | `ticket` | `reason` | Ticket dừng, người làm → Bị chặn |
| `ticket_returned` | `ticket`, `stage` | `reason` | Ticket quay về `stage`, chờ giao lại (QC/review FAIL, giám đốc cho chạy lại) |
| `handoff` | `ticket`, `agent`, `summary` | `stage`, `kind` (`done`/`qc_pass`/`qc_fail`) | Agent bàn giao kết quả; bước sau đọc trong prompt (`report_done`/`report_qc` ghi) |
| `ticket_done` | `ticket` | `reason` | Đóng ticket ngay (dùng cho ticket theo phiên); cảnh báo nếu còn câu hỏi mở |
| `log` | `message` | `agent` | Một dòng tự do trong log hoạt động |
| `session` | `agent`, `session` | `ticket`, `stage`, `transcript`, `cwd`, `phase` (`start`/`end`) | Hook SessionStart/SessionEnd nối phiên Claude Code với agent/ticket. Không đổi trạng thái, chỉ dùng cho `agents-office metrics` |

App **không tự áp luật**, chỉ hiển thị đúng những gì được ghi. Ví dụ: không tự chặn QC
quá 2 vòng (agent phải ghi `ticket_blocked`). Riêng trường hợp đóng/chuyển stage khi
còn câu hỏi mở thì app ghi cảnh báo ⚠ để giám đốc thấy.

## Kênh ngược: câu trả lời về lại agent

Câu trả lời của giám đốc cũng là event (`question_answered`, `by: "director"`), ghi vào
cùng file. Agent chờ câu trả lời bằng cách đọc lại log; cách đơn giản nhất là dùng CLI:

```bash
# Hỏi rồi chờ; in câu trả lời ra stdout. Hết --timeout thì thoát mã 2.
agents-office ask --ticket HDBCD-1201 --agent a4 --topic fee_boundary \
  --location FeeService.cs:142 --snippet-file /tmp/snip.cs \
  --issue "Kỳ hạn đúng 12 tháng có được giảm phí không?" \
  -o "Giữ >" -o "Đổi >= theo spec" --suggested 1 --blocking --timeout 3600
```

Nếu ticket đã có quyết định cho cùng `topic`, `ask` in quyết định đó ngay, ghi
`decision_reused` và **không** hỏi lại. `--no-wait` chỉ ghi câu hỏi rồi in id.

Các lệnh khác:

```bash
agents-office emit stage_started ticket=HDBCD-1201 stage=build 'assignees=["a4"]'
agents-office emit qc_result ticket=HDBCD-1201 result=FAIL --by a9
agents-office answer Q-1a2b3c "Đổi >= theo spec"   # trả lời không qua UI
agents-office --events                              # mở UI trên log mặc định
```

Giá trị `key=value` được parse như JSON nếu được (`true`, `3`, `["a4"]`), nếu không thì là chuỗi.
