# DIR-cf2d74 — Panel usage Claude: cửa sổ 5 giờ + giới hạn tuần

## Yêu cầu (giám đốc)
- Panel nhỏ nhưng rõ, xem tiện.
- Thêm panel không được làm vỡ UI hiện có.

## Quyết định đã chốt
- **Nguồn dữ liệu (Q-b1d5a9, topic `usage_data_source`) = A: snapshot từ statusLine.**
  Claude Code đưa `rate_limits.five_hour` / `rate_limits.seven_day`
  (`used_percentage`, `resets_at`) vào JSON stdin của lệnh statusLine. Ta thêm lệnh
  `agents-office statusline` ghi snapshot ra file; panel chỉ đọc file. **Không đụng token /
  `~/.claude/.credentials.json`, không gọi API nào.**
- Giới hạn đã biết: statusLine chỉ chạy ở phiên interactive (phiên `--print` của dispatcher không
  có). Panel vì thế hiện "cập nhật lúc…" và làm mờ khi dữ liệu cũ.
- Vị trí (LEAD chốt): một panel cao 4 dòng (kể cả viền) ở **đầu cột phải** của cả hai màn hình:
  `OfficeScreen` (`#side`, rộng 58) và `BuildingScreen` (`#bside`, rộng 64). Usage tính theo tài
  khoản nên hai màn hình hiện cùng dữ liệu.

## Contract

### `src/agents_office/usage.py` (mới)
```python
ENV_USAGE = "AGENTS_OFFICE_USAGE"          # ghi đè đường dẫn file
def usage_path() -> Path                   # $AGENTS_OFFICE_USAGE hoặc ~/.config/agents-office/usage.json
STALE_AFTER = timedelta(minutes=15)

@dataclass(frozen=True)
class UsageWindow:
    used_percentage: float                 # 0..100 (kẹp lại nếu ngoài khoảng)
    resets_at: datetime | None             # tz-aware UTC

@dataclass(frozen=True)
class UsageSnapshot:
    five_hour: UsageWindow | None
    seven_day: UsageWindow | None
    updated_at: datetime                   # tz-aware UTC
    def is_stale(self, now: datetime | None = None) -> bool   # now - updated_at > STALE_AFTER

def parse_statusline(payload: dict, now: datetime | None = None) -> UsageSnapshot | None
    # None nếu không có rate_limits hoặc cả 2 cửa sổ đều thiếu/sai kiểu. Không raise.
    # resets_at: epoch giây (int/float); > 1e12 thì coi là mili giây; thiếu/sai → None.
def save(snapshot: UsageSnapshot, path: Path | None = None) -> None
    # ghi nguyên tử (file tạm cùng thư mục + os.replace), tạo thư mục cha nếu thiếu
def load(path: Path | None = None) -> UsageSnapshot | None
    # thiếu file / JSON hỏng / sai schema → None, không raise
def statusline_text(payload: dict, snap: UsageSnapshot | None) -> str
    # 1 dòng ngắn cho statusLine, ví dụ "dev1 · DIR-x · 5h 42% · tuần 18%"
    # (agent/ticket lấy từ env AGENTS_OFFICE_AGENT / AGENTS_OFFICE_TICKET nếu có)
```
Định dạng file `usage.json`:
```json
{"updated_at": "2026-12-01T07:30:00+00:00",
 "five_hour": {"used_percentage": 42.0, "resets_at": 1764577800},
 "seven_day": {"used_percentage": 18.0, "resets_at": 1765000000}}
```
Cửa sổ thiếu thì là `null`.

### CLI: `agents-office statusline`
- Đọc JSON từ stdin; có `rate_limits` hợp lệ thì `save()`; in `statusline_text(...)` ra stdout.
- Giống `hook`: **mọi lỗi đều nuốt, luôn exit 0**, stdin rác/rỗng vẫn in được một dòng.
- Không có snapshot mới thì **không** ghi đè file cũ.

### `launch.py` — `build_plan`
Thêm vào `settings` truyền qua `--settings`:
`"statusLine": {"type": "command", "command": shlex.join(_office_cmd("statusline"))}`.

### Widget `UsagePanel` (trong `widgets.py`, id `usage`)
- `Static`, viền `round`, `border_title = "Usage Claude"`, `border_subtitle = "cập nhật HH:MM"` (giờ local).
- 2 dòng nội dung, mỗi dòng ≤ 40 ký tự (vừa cột 58/64, không wrap):
  ```
  5h    ██████░░░░  42%  reset 14:30
  Tuần  ██░░░░░░░░  18%  reset T2 09:00
  ```
  - Thanh 10 ô; màu: < 70% xanh, 70–89% vàng, ≥ 90% đỏ.
  - reset 5h: `HH:MM`; reset tuần: thứ viết tắt (T2…T7, CN) + `HH:MM`, giờ local.
  - `resets_at` đã qua → hiện `đã reset` thay cho % (số cũ không còn đúng).
  - Thiếu một cửa sổ → dòng đó hiện `—`.
- Không có file / file hỏng: một dòng mờ `Chưa có dữ liệu · cần phiên Claude có statusline`.
- Dữ liệu cũ (`is_stale`) → cả panel màu muted, subtitle `cũ · HH:MM`.
- Tự đọc lại file mỗi 30 giây (`set_interval`), **không** phụ thuộc tick giả lập/pause.
- Hàm render thuần `render_usage(snap, now) -> str` để test không cần app.

### Layout / CSS
- `office.tcss`: `#usage { height: 4; border: round $panel-lighten-2; padding: 0 1; }`;
  `UsagePanel` là con **đầu tiên** của `#side`. `#detail` / `#tickets` / `#log` giữ tỉ lệ fr cũ.
- `building.tcss`: tương tự, con đầu tiên của `#bside`.
- Không đổi binding, không đổi id/widget hiện có.

## Các bước & người làm
1. **DEV (dev1)**: `usage.py` + test đơn vị (`tests/test_usage.py`): parse đủ/thiếu cửa sổ/không có
   rate_limits/kiểu sai; giây vs mili giây; kẹp %; save/load roundtrip; file hỏng → None; is_stale.
2. **DEV (dev1)**: CLI `statusline` + gắn `statusLine` trong `launch.build_plan`; test: stdin rác → exit 0,
   có rate_limits → ghi file; không có → không ghi đè; plan có `statusLine`.
3. **DEV (dev1)**: `UsagePanel` + CSS ở hai màn hình; test pilot: mount OfficeScreen & BuildingScreen
   ở 80x24 và 160x48 không lỗi, `#usage` nằm trong vùng cột phải và không chồng `#detail`/`#floor-detail`;
   test `render_usage` cho 3 trạng thái (có dữ liệu / không dữ liệu / cũ / đã reset).
   **conftest: fixture autouse đặt `AGENTS_OFFICE_USAGE` về tmp_path** để test không chạm file thật.
4. **DEV (dev1)**: README: mục "Usage Claude" (cách gắn `agents-office statusline` vào statusline
   toàn cục `~/.claude/settings.json`, giới hạn phiên `--print`), thêm `usage.py` vào phần Cấu trúc.
   `uv sync && uv run pytest` xanh.
5. **REVIEW**: diff, case biên thời gian/múi giờ, ghi file nguyên tử, không lộ dữ liệu nhạy cảm.
6. **QC**: chạy app thật (`uv run agents-office`, `--demo`) ở terminal nhỏ/lớn; pipe JSON mẫu vào
   `agents-office statusline` để thấy panel đổi trong ≤ 30 giây; xác nhận UI cũ không vỡ.

## Ngoài phạm vi
- Gọi API Anthropic / đọc credential; ước lượng từ transcript.
- `spend_limit`, `seven_day_opus/sonnet`.
