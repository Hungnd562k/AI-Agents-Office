# DIR-8a53ea — Panel tích chọn allowed tools ở màn hình thêm/sửa office

## Yêu cầu (giám đốc)
Ở màn hình add/edit office (`SetupScreen`, phím `a` / `e` ở tòa nhà) thêm một panel liệt kê các
công cụ có sẵn trên máy, **tích sẵn các công cụ gợi ý** dựa trên spec dự án sau khi dò (stack,
lệnh build/test, repo, Jira, database + công cụ dò được). Giám đốc bỏ/thêm dấu tích, kết quả được
ghi vào `[dispatch] allowed_tools` của `.office/office.toml`.

## Hiện trạng
- `discover()` (CLI trên PATH, MCP, skill) chỉ chạy **lúc submit** (`SetupScreen._run`).
- `default_allowed_tools(a, d)` (`office_setup.py:450`) sinh danh sách quyền; `apply_setup` ghi
  thẳng vào `allowed_tools`, giám đốc chỉ chỉnh được qua ô text `extra_tools`.
- `load_config` không đọc lại `allowed_tools`.
- `dispatch.load_config` (`dispatch.py:100`): `allowed_tools` rỗng → `BASE_TOOLS`; luôn cộng
  `extra_tools` và `READONLY_SHELL` (khi có Bash).

## Quyết định (LEAD chốt)
1. **Ứng viên trong panel** (3 nhóm, thứ tự cố định):
   - `builtin`: `Read, Edit, Write, Glob, Grep, NotebookEdit, TodoWrite, Skill, WebFetch, WebSearch`.
   - `shell`: `Bash(<c>:*)` cho `SAFE_SHELL` + lệnh đầu của build/test (`command_heads`) + **mọi CLI
     dò được** (`d.cli`), bỏ trùng; **không** liệt kê `dispatch.READONLY_SHELL` (luôn được phép).
     Thứ tự: SAFE_SHELL theo thứ tự khai báo, rồi phần còn lại sắp theo tên.
   - `mcp`: `mcp_tool_prefix(name)` cho mọi MCP có status `connected`/`configured`, sắp theo tên
     (không phân biệt hoa thường). MCP `failed`/`needs-auth` không hiện.
   - Skill không liệt kê riêng (đã gói trong tool `Skill`); hint ghi rõ điều này.
   - Mục đã lưu trong config nhưng không còn trong danh sách dò được vẫn hiện (đã tích), nhóm suy
     từ tiền tố (`Bash(` → shell, `mcp__` → mcp, còn lại → builtin) — không âm thầm mất quyền.
2. **Gợi ý (tích sẵn)** = `default_allowed_tools(a, d)` bỏ phần `extra_tools` → không đổi logic
   gợi ý hiện có (docker/kubectl/gh không khớp host, Google Drive, chrome… hiện nhưng không tích).
3. **Thêm office**: tích theo gợi ý. **Sửa office**: tích theo `allowed_tools` đã lưu (tôn trọng
   lựa chọn cũ); config cũ không có khóa `allowed_tools` → theo gợi ý.
4. Nút **"↺ Tích theo gợi ý"** đặt lại dấu tích theo gợi ý tính từ câu trả lời hiện tại trên form.
   Đổi stack/Jira/database… **không** tự đổi dấu tích (không đè lựa chọn tay).
5. **Dò công cụ khi mở màn hình**: worker nền gọi `discover_fn(path, use_claude=self.use_claude)`;
   trong lúc dò panel hiện "⏳ Đang dò công cụ…". Nút `#detect` (dò lại thư mục) cũng dò lại công
   cụ; khi dò lại giữ dấu tích của mục còn tồn tại, mục mới thì tích nếu được gợi ý.
   Submit **dùng lại** kết quả đã dò nếu path và `use_claude` không đổi, ngược lại dò lại như cũ.
6. `extra_tools` (ô text) giữ nguyên: dùng cho mục tự gõ (vd `Bash(make:*)`), luôn được cộng vào.
7. Panel đã nạp mà không tích mục nào → lỗi validate "Chọn ít nhất một công cụ cho agent chạy nền"
   (tránh ghi `[]` rồi dispatch lặng lẽ quay về `BASE_TOOLS`).

## Contract

### `src/agents_office/office_setup.py`
```python
BUILTIN_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "NotebookEdit", "TodoWrite", "Skill",
                 "WebFetch", "WebSearch")

@dataclass  # OfficeAnswers: thêm trường cuối
    allowed_tools: list[str] | None = None   # None = chưa chọn tay → dùng gợi ý

@dataclass(frozen=True)
class ToolChoice:
    value: str        # "Read" | "Bash(git:*)" | "mcp__codegraph"
    label: str        # vd "git — Git", "codegraph (stdio · connected)", "Read"
    group: str        # "builtin" | "shell" | "mcp"
    suggested: bool

def suggested_tools(a: OfficeAnswers, d: Discovery) -> list[str]
    # default_allowed_tools(a, d) trừ extra_tool_list(a)
def tool_choices(a: OfficeAnswers, d: Discovery,
                 selected: Iterable[str] = ()) -> list[ToolChoice]
    # ứng viên theo Quyết định 1, + các mục trong `selected` chưa có (trừ extra_tools);
    # không trùng value; thứ tự: builtin → shell → mcp
def final_allowed_tools(a: OfficeAnswers, d: Discovery) -> list[str]
    # a.allowed_tools is None → default_allowed_tools(a, d)
    # ngược lại → dict.fromkeys([*a.allowed_tools, *extra_tool_list(a)])
```
- `OfficeAnswers.validate()`: `allowed_tools == []` → lỗi ở Quyết định 7.
- `load_config`: `allowed_tools` = list đã lưu **trừ** `extra_tools` (để không nhân đôi khi lưu
  lại); thiếu khóa → `None`.
- `apply_setup`: `dump_config(a, final_allowed_tools(a, d))`. Định dạng `office.toml` không đổi;
  sửa comment dòng `allowed_tools` thành "# Chọn ở panel công cụ (phím e); mục tự gõ để ở extra_tools."

### `src/agents_office/setup_screen.py` (mục 6 "Agent chạy nền")
- Ngay trước ô "Quyền thêm": tiêu đề `Công cụ agent chạy nền được dùng`, hint "Tích sẵn theo gợi ý
  từ stack/lệnh build-test/repo/Jira/DB. Skill dùng qua tool Skill; lệnh chỉ đọc (which, stat…)
  luôn được phép."
- `Vertical(id="tools-box")` chứa `Static(id="tools-status")` + 3 `SelectionList[str]` (Textual)
  id `tools-builtin`, `tools-shell`, `tools-mcp` (class `tools-list`), mỗi list có `border_title`
  tên nhóm; nhóm rỗng thì ẩn. `Button("↺ Tích theo gợi ý", id="tools-suggest")`.
- State: `self.found: Discovery | None`, `self._scan_key: tuple[Path, bool] | None`.
- `answers()`: `allowed_tools` = giá trị đã tích (thứ tự như danh sách hiện) nếu panel đã nạp, ngược
  lại `self.initial.allowed_tools`.
- Kích thước: mỗi list `height: auto; max-height: 12` trong `office.tcss`/`building.tcss` (file
  nào đang style `#setup` thì sửa file đó); không làm vỡ layout form hiện có.

### Docs
- `docs/office-setup.md`: dòng mục 6 + đoạn "Submit làm gì" (dò công cụ chạy ngay khi mở màn hình).
- `docs/dispatch.md`: `allowed_tools` chọn ở panel, `extra_tools` cho mục tự gõ.

## Các bước (DEV)
1. `office_setup.py`: `BUILTIN_TOOLS`, `ToolChoice`, `suggested_tools`, `tool_choices`,
   `final_allowed_tools`, trường `allowed_tools`, validate, `load_config`, `apply_setup`.
   Test (`tests/test_office_setup.py` hoặc `tests/test_dispatch.py`):
   - gợi ý = default trừ extras; docker / Google Drive / chrome có trong choices nhưng
     `suggested=False`; READONLY_SHELL không có; MCP failed không có;
   - `selected` chứa mục lạ (`mcp__old`) → xuất hiện, group `mcp`;
   - `final_allowed_tools`: None → default; list tay (bỏ `Bash(rg:*)`) được tôn trọng + extras;
   - round-trip dump/load: `allowed_tools` đọc lại không chứa extras; config không có khóa → None;
   - validate `allowed_tools=[]` báo lỗi.
2. `setup_screen.py` + tcss: panel, worker dò khi mount, nút gợi ý, dùng lại discovery khi submit.
   Test pilot (dùng `fake_discover`/`RICH` có sẵn):
   - thêm office: panel nạp, mục gợi ý được tích, mục không gợi ý chưa tích; bỏ tích một mục →
     submit → `office.toml` `allowed_tools` không có mục đó;
   - sửa office: dấu tích theo `allowed_tools` đã lưu; "↺ Tích theo gợi ý" đặt lại;
   - `discover_fn` chỉ được gọi 1 lần cho mở + submit (đếm số lần gọi).
3. Cập nhật docs. `uv run pytest` xanh.

## Kiểm thử QC (gợi ý)
- Mở `a` trong một repo Python có `gh`, `docker`: `Bash(uv:*)`, `Bash(git:*)` tích; `Bash(docker:*)`
  hiện nhưng không tích.
- Bỏ tích một MCP, lưu, mở `e`: vẫn bỏ tích; `office.toml` không có MCP đó; agent chạy nền không
  nạp MCP đó (`--strict-mcp-config`).
- Bỏ hết dấu tích → báo lỗi, không ghi file.
