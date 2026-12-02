# DIR-1e3104 — Loading tips

## Yêu cầu
Hiện tip hữu ích khi dùng agents-office ở những lúc chờ (loading); tip lưu trong file text định dạng phù hợp.

## Quyết định (LEAD)
- **File**: `src/agents_office/tips.txt` (UTF-8, một tip một dòng; dòng trống và dòng bắt đầu bằng `#` bỏ qua). Thuần text, sửa tay dễ, không cần parser; hatchling tự đóng gói file trong package (như `roster_template.toml`).
- **Module mới** `src/agents_office/tips.py`:
  - `load_tips(path: Path | None = None) -> list[str]` — đọc `tips.txt` bằng `importlib.resources.files("agents_office") / "tips.txt"` (mẫu: `roster.py:238-239`) khi `path=None`; strip, bỏ dòng trống/`#`; file thiếu/lỗi → `[]` (không bao giờ raise).
  - `random_tip(tips: list[str] | None = None, rng: random.Random | None = None) -> str | None` — chọn ngẫu nhiên; list rỗng → `None`. `tips=None` → `load_tips()`.
- **Chỗ hiển thị** (2 nơi):
  1. `setup_screen.py:236-238` `_start_scan`: status = `SCANNING` + (nếu có tip) `"\n💡 " + tip`. Sửa cả `compose` dòng 199 (giữ `SCANNING` ban đầu, không cần tip). Tip phải mất cùng status khi `_scanned`/`_scan_failed` (hai hàm đã `update` lại status — không đổi).
  2. `building_app.py:484` `action_reload` (không quiet) và `BuildingScreen.on_mount` (348): khi tải building lần đầu gọi `self.app.notify("💡 " + tip, title="Mẹo", timeout=6)` nếu có tip. Chỉ lần mở app, không mỗi poll.
- Không thêm dependency, không đổi `office.toml`.

## Nội dung tips.txt
~12-15 tip tiếng Việt, ngắn (<100 ký tự), đúng thực tế: phím `a`/`e` thêm/sửa office, `enter` vào phòng, panel chọn allowed tools, `docs/dispatch.md`, `docs/office-setup.md`, câu hỏi giám đốc (ask_director) chờ ở lobby, token chỉ ở biến môi trường, v.v. Đọc `building_app.py` BINDINGS (dòng 303) để lấy đúng phím trước khi viết.

## Test (`tests/test_tips.py`)
- `load_tips(tmp_path/"t.txt")` bỏ dòng trống + `#`, strip khoảng trắng.
- `load_tips(path không tồn tại)` → `[]`.
- `load_tips()` mặc định: danh sách không rỗng, mỗi tip không rỗng, không chứa `\n`.
- `random_tip([])` → `None`; `random_tip(["a"])` → `"a"`; với `random.Random(0)` ổn định.
- Setup screen: thêm vào test sẵn có của `SetupScreen` (xem `tests/test_office_setup.py`/`test_app.py`) một ca: `discover_fn` bị chặn → `#tools-status` chứa `SCANNING` và `💡`; sau khi dò xong status không còn tip.
- Chạy hẹp `uv run pytest tests/test_tips.py`, rồi cả bộ trước commit.

## Docs
Thêm mục ngắn "Loading tips" vào `README.md`: cách thêm tip bằng cách sửa `tips.txt`.

## Bước sau
DEV: làm theo trên, 1 commit trên `agent/DIR-1e3104`. Không có điểm nhập nhằng cần hỏi giám đốc.
