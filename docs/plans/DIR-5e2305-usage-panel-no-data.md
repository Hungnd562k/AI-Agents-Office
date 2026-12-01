# DIR-5e2305 — Panel usage không có dữ liệu sau khi khởi động lại app

## Báo lỗi (giám đốc)
"Tắt app đi bật lại nhưng vẫn không thấy panel usage đâu cả."

## Đã kiểm chứng (LEAD, bước Kế hoạch)
- Code DIR-cf2d74 (`a5f5eb9`, `eea2aa1`) đã nằm trên `main`; checkout chính đang ở `main`.
- `agents-office` cài bằng `uv tool`, **editable** trỏ vào `/home/hungnd/private/AI-Agents-Office/src`
  → app chạy đúng code mới, không phải bản cũ.
- Chạy `BuildingApp` headless (160x45): `#usage` có render ở `Region(x=97, y=1, w=63, h=4)`,
  `snapshot=None`. `uv run pytest -q tests/test_usage.py` → 47 passed.
- `~/.config/agents-office/usage.json` **không tồn tại** (trong thư mục chỉ có `building.toml`,
  `secrets.toml`).

## Nguyên nhân gốc
Mọi phiên agent do dispatcher mở đều là `claude … --print -- <prompt>` (`launch.py:193`).
Claude Code **chỉ gọi lệnh statusLine ở phiên interactive**, nên `agents-office statusline`
không bao giờ chạy → `usage.json` không bao giờ được ghi → panel luôn chỉ có dòng mờ
"Chưa có dữ liệu · cần phiên Claude có statusline" (dễ bị coi là "không có panel").
Giới hạn này đã được ghi trong plan DIR-cf2d74 nhưng thực tế làm panel vô dụng với luồng office.

## Quyết định đã chốt
- **Q-89631c (topic `usage_data_source_print_sessions`) = A**: lấy usage từ chính các phiên
  `--print` bằng `--output-format stream-json`, bắt sự kiện rate-limit (nếu Claude Code phát)
  để ghi `usage.json`. ANALYST xác minh định dạng sự kiện trước. **Kèm B làm dự phòng**: lệnh gắn
  statusline toàn cục + dòng trống trong panel thành hướng dẫn cụ thể.
- **Q-bad36c (topic `usage_panel_symptom`)**: giám đốc thấy khung "Usage Claude" nhưng chỉ có
  dòng mờ "Chưa có dữ liệu…" → layout không lỗi, **bỏ bước 0**; lỗi nằm ở nguồn dữ liệu.
- Vẫn giữ ràng buộc DIR-cf2d74: **không đọc credential, không gọi API Anthropic**.

## Các bước & người làm

### 1. ANALYST (analyst) — xác minh định dạng stream-json (chặn bước 2)
- Chạy một phiên rẻ: `claude -p --output-format stream-json --verbose "trả lời OK"` (ghi lại
  `claude --version`), lưu toàn bộ dòng JSON ra file mẫu `tests/fixtures/stream_json_sample.jsonl`
  (xóa mọi trường nhạy cảm: session_id có thể giữ, không có token).
- Trả lời rõ: có sự kiện nào mang thông tin rate-limit không (vd `type: "rate_limit_event"` /
  `rate_limit_info`…)? Trường nào: loại cửa sổ (5h / 7 ngày), % đã dùng (`utilization`?),
  `resets_at` (giây hay ms?), `status`. Có phát ở **mọi** phiên hay chỉ khi gần chạm giới hạn?
- Nếu **không có** sự kiện mang % dùng → dừng hướng A, báo LEAD; chỉ làm bước 3 (B).
- Bàn giao: mapping trường sự kiện → `UsageWindow(used_percentage, resets_at)`.

### 2. DEV (dev1) — dispatcher dùng stream-json và ghi usage
Contract:
- `launch.build_plan`: khi có `prompt` (nhánh `--print`) thêm
  `--output-format stream-json --verbose` trước `--print`. Phiên interactive giữ nguyên.
- `usage.py`: thêm
  ```python
  def parse_stream_event(event: dict, now: datetime | None = None) -> UsageSnapshot | None
      # None nếu không phải sự kiện rate-limit hợp lệ. Không raise.
  def merge(old: UsageSnapshot | None, new: UsageSnapshot) -> UsageSnapshot
      # sự kiện có thể chỉ mang 1 cửa sổ: giữ cửa sổ kia từ snapshot cũ (nếu chưa reset)
  ```
- `dispatch.run_agent`: nếu cmd có `--output-format stream-json` thì đọc stdout của claude
  **theo dòng** (Popen, stdout=PIPE), với mỗi dòng:
  - JSON hợp lệ → `parse_stream_event`; có snapshot → `usage.save(usage.merge(usage.load(), snap))`
    (lỗi IO nuốt, không làm chết phiên).
  - Ghi vào `.log` một bản **dễ đọc** (text assistant, tên tool đang gọi, dòng `result` cuối),
    không ghi JSON thô (log đang được người đọc khi có lỗi — `dispatch.py:327`).
  - Dòng không phải JSON → ghi nguyên văn.
  - Mã thoát và file `.exit` giữ đúng hành vi cũ.
- Test: fixture từ bước 1 → `parse_stream_event`/`merge`; `run_agent` với cmd giả (script python
  in vài dòng JSON mẫu) → `usage.json` được ghi, `.log` dễ đọc, `.exit` đúng mã; `build_plan` có/không
  có prompt → có/không có `--output-format stream-json`.

### 3. DEV (dev1) — dự phòng B
- CLI `agents-office usage --install-statusline`: gắn `statusLine` (lệnh `agents-office statusline`
  qua đường dẫn tuyệt đối của `sys.executable -m agents_office`) vào `~/.claude/settings.json`;
  **đã có statusLine khác thì không ghi đè**, in hướng dẫn và exit 1 (trừ khi `--force`).
  Ghi nguyên tử, giữ nguyên các khóa khác. `agents-office usage` (không cờ) in snapshot hiện tại + đường dẫn file.
- `widgets.USAGE_EMPTY` → 2 dòng hướng dẫn ngắn (≤ 40 ký tự/dòng, vừa panel), vd:
  `Chưa có dữ liệu usage` / `chạy agent hoặc: agents-office usage --install-statusline`
  (cắt ellipsis nếu dài; DEV chọn câu chữ vừa 40 ký tự).
- Test: settings rỗng / có statusLine khác / file JSON hỏng (không ghi đè, báo lỗi).

### 4. DEV — README
Mục "Usage Claude": nguồn dữ liệu mới (stream-json của phiên agent) + `usage --install-statusline`.
`uv sync && uv run pytest` xanh.

### 5. REVIEW (rev)
Đọc stdout theo dòng không deadlock/không mất output khi claude ghi nhiều; stderr vẫn vào `.log`;
không lộ token/nội dung nhạy cảm vào usage.json; merge cửa sổ đúng khi đã reset.

### 6. QC (test)
- Dispatch một ticket nhỏ thật → sau khi phiên agent chạy, `~/.config/agents-office/usage.json`
  xuất hiện và panel hiện số trong ≤ 30 giây; `.log` của run vẫn đọc được.
- `agents-office usage --install-statusline` trên HOME tạm (không đụng settings thật).
- UI cũ không vỡ ở 80x24 và 160x48.

## Ngoài phạm vi
- Đọc credential / gọi endpoint usage của Anthropic (phương án C, đã loại).

## Kết quả (merge vào main)
- Commit: e1c2739 (stream-json + `usage --install-statusline`), c3993ca (đọc `unifiedWindows`
  theo định dạng thật của claude 2.1.333, khóa file khi ghi usage, log UTF-8).
- REVIEW PASS 2 vòng; QC vòng 1 FAIL (thiếu `unifiedWindows`), vòng 2 PASS. `uv run pytest` → 243 passed.
- Chưa xác minh bằng phiên `claude -p` thật (lệnh bị từ chối quyền trong các phiên agent);
  định dạng lấy từ mã binary claude 2.1.333. Fixture `tests/fixtures/stream_json_sample.jsonl`
  vẫn là mẫu tổng hợp. Xác minh cuối: sau merge, chạy một agent qua dispatcher rồi kiểm
  `~/.config/agents-office/usage.json` có 2 cửa sổ và panel hiện %.
- Nit còn lại: `cli.py` statusline gọi `usage.save` không khóa (snapshot đủ, ghi nguyên tử —
  chấp nhận); file `usage.json.lock` nằm lại trong thư mục config; khóa fcntl không có trên Windows.
