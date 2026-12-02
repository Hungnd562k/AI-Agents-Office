"""Màn hình thiết lập office: hỏi giám đốc vài câu rồi hình thành workflow.

Phím `a` ở tòa nhà mở màn hình này (thêm mới), `e` mở với office đang chọn (sửa).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from rich.markup import escape
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (Button, Footer, Header, Input, Label, Select, SelectionList, Static,
                             Switch, TextArea)
from textual.widgets.selection_list import Selection
from textual.worker import get_current_worker

from agents_office.building import Building, load_building, slug
from agents_office.discovery import Discovery, discover
from agents_office.office_setup import (CICD_KINDS, TOOL_GROUPS, CicdSpec, JiraSpec,
                                        OfficeAnswers, RepoSpec, SetupResult, apply_setup,
                                        detect_project, key_taken, load_config, tool_choices)
from agents_office.tips import random_tip

SAVED = "(đã lưu, để trống = giữ nguyên)"
PAT_HINT = "PAT, hoặc $TEN_BIEN để lấy từ biến môi trường"
TOOL_GROUP_TITLES = {"builtin": "Tool của Claude Code", "shell": "Lệnh shell",
                     "mcp": "MCP server"}
SCANNING = "⏳ Đang dò công cụ…"


class RepoRow(Horizontal):
    def __init__(self, repo: RepoSpec | None = None) -> None:
        super().__init__(classes="repo-row")
        self.repo = repo or RepoSpec("")

    def compose(self) -> ComposeResult:
        r = self.repo
        yield Input(r.url, placeholder="https://gitlab.com/nhom/repo.git", classes="repo-url")
        yield Input(r.note, placeholder="BE / FE / …", classes="repo-note")
        yield Input(placeholder=SAVED if r.token_ref else PAT_HINT, password=True,
                    classes="repo-pat")
        yield Button("✕", classes="repo-del", variant="error")

    def value(self) -> RepoSpec:
        url = self.query_one(".repo-url", Input).value.strip()
        return RepoSpec(url, self.query_one(".repo-note", Input).value.strip(),
                        token=self.query_one(".repo-pat", Input).value,
                        token_ref=self.repo.token_ref if url == self.repo.url else "")

    @on(Button.Pressed, ".repo-del")
    def remove_row(self) -> None:
        self.remove()


def field(label: str, widget, hint: str = "") -> Vertical:
    parts = [Label(label, classes="q-label"), widget]
    if hint:
        parts.append(Static(hint, classes="q-hint"))
    return Vertical(*parts, classes="q-field")


class SetupScreen(Screen[SetupResult | None]):
    """Form các câu hỏi. Mở màn hình → dò công cụ (nền) → panel tích chọn công cụ.
    Submit → ghi config/workflow/prompt (dùng lại kết quả dò nếu thư mục không đổi)."""

    BINDINGS = [
        Binding("ctrl+s", "submit", "Hình thành workflow"),
        Binding("escape", "cancel", "Hủy"),
    ]

    def __init__(self, path: Path | str, *, building: Building | None = None,
                 use_claude: bool = True,
                 discover_fn: Callable[..., Discovery] = discover) -> None:
        super().__init__()
        self.building = building if building is not None else load_building()
        self.discover_fn = discover_fn
        self.use_claude = use_claude
        path = Path(path).expanduser().resolve()
        self.existing = load_config(path)
        self.initial = self.existing or self._guess(path)
        self.title = "Sửa thiết lập văn phòng" if self.existing else "Thêm văn phòng mới"
        self.sub_title = str(path)
        self.found: Discovery | None = None             # kết quả dò công cụ gần nhất
        self._scan_key: tuple[Path, bool] | None = None  # (path, use_claude) của lần dò đó
        self._tools_loaded = False                      # panel công cụ đã có danh sách

    @staticmethod
    def _guess(path: Path) -> OfficeAnswers:
        info = detect_project(path)
        return OfficeAnswers(path=path, name=path.name, project="", repos=info.repos,
                             stack=", ".join(info.stack), build_cmd=" ; ".join(info.build),
                             test_cmd=" ; ".join(info.test),
                             main_branch=info.main_branch or "main")

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        a = self.initial
        j = a.jira or JiraSpec("")
        c = a.cicd or CicdSpec("GitLab CI")
        yield Header()
        with VerticalScroll(id="setup"):
            yield Static("Trả lời các câu dưới đây; mục (tùy chọn) có thể bỏ qua. "
                         "Ctrl+S để hình thành workflow, Esc để hủy.", classes="q-intro")

            yield Static("1. Văn phòng", classes="q-section")
            yield field("Thư mục gốc của bộ service *", Input(str(a.path), id="path"),
                        "Thư mục chứa code (một repo, hoặc nhiều repo đặt cạnh nhau)")
            with Horizontal(classes="q-row"):
                yield field("Tên văn phòng *", Input(a.name, id="name"))
                yield field("Key (định danh ngắn)", Input(a.key if self.existing else "",
                                                           placeholder=slug(a.name), id="key"))
            yield field("Văn phòng làm dự án gì? *",
                        TextArea(a.project, id="project", soft_wrap=True),
                        "Mô tả nghiệp vụ, phạm vi, người dùng. Agent nào cũng đọc phần này.")
            yield Button("↻ Dò lại thư mục (stack, lệnh build/test, git remote)", id="detect")

            yield Static("2. Repositories (tùy chọn)", classes="q-section")
            yield Static("URI repo + PAT (quyền đọc code / tạo MR). Đã điền sẵn từ git remote.",
                         classes="q-hint")
            with Vertical(id="repos"):
                for r in a.repos:
                    yield RepoRow(r)
            yield Button("+ Thêm repo", id="add-repo")

            yield Static("3. Jira (tùy chọn)", classes="q-section")
            with Horizontal(classes="q-switch"):
                yield Switch(value=a.jira is not None, id="jira-on")
                yield Label("Dự án có dùng Jira")
            with Vertical(id="jira-box", classes="toggle-box"):
                yield field("URL Jira", Input(j.url, placeholder="https://cty.atlassian.net",
                                              id="jira-url"))
                with Horizontal(classes="q-row"):
                    yield field("Project key", Input(j.project, placeholder="HDBCD",
                                                     id="jira-project"))
                    yield field("Email / user", Input(j.user, id="jira-user"))
                yield field("PAT / API token", Input(
                    placeholder=SAVED if j.token_ref else PAT_HINT, password=True,
                    id="jira-pat"))

            yield Static("4. CI/CD (tùy chọn)", classes="q-section")
            with Horizontal(classes="q-switch"):
                yield Switch(value=a.cicd is not None, id="cicd-on")
                yield Label("Có pipeline CI/CD")
            with Vertical(id="cicd-box", classes="toggle-box"):
                with Horizontal(classes="q-row"):
                    yield field("Nền tảng", Select([(k, k) for k in CICD_KINDS], value=c.kind,
                                                   allow_blank=False, id="cicd-kind"))
                    yield field("URL pipeline / server", Input(c.url, id="cicd-url"))
                yield field("Các môi trường theo thứ tự", Input(c.environments, id="cicd-envs"))
                with Horizontal(classes="q-switch"):
                    yield Switch(value=c.prod_needs_approval, id="cicd-approval")
                    yield Label("Deploy prod phải hỏi giám đốc trước")
                yield field("PAT CI/CD", Input(
                    placeholder=SAVED if c.token_ref else PAT_HINT + " (bỏ trống nếu dùng PAT repo)",
                    password=True, id="cicd-pat"))

            yield Static("5. Bổ sung (đề xuất thêm)", classes="q-section")
            yield field("Stack", Input(a.stack, id="stack"))
            with Horizontal(classes="q-row"):
                yield field("Lệnh build", Input(a.build_cmd, id="build"))
                yield field("Lệnh test", Input(a.test_cmd, id="test"))
            with Horizontal(classes="q-row"):
                yield field("Nhánh chính", Input(a.main_branch, id="main-branch"))
                yield field("Tiền tố nhánh của agent", Input(a.branch_prefix, id="prefix"))
                yield field("Số DEV", Select([(str(n), n) for n in range(1, 5)],
                                             value=a.dev_count, allow_blank=False, id="devs"))
            yield field("Tài liệu nghiệp vụ / Confluence (mỗi dòng một link)",
                        TextArea(a.docs, id="docs", soft_wrap=True))
            yield field("Database agent được đọc (bỏ trống nếu không)",
                        Input(a.database, placeholder="SQL Server 2019 (dev)", id="database"),
                        "Agent chỉ đọc; thay đổi dữ liệu phải viết migration và hỏi giám đốc")

            yield Static("6. Agent chạy nền (bộ điều phối)", classes="q-section")
            with Horizontal(classes="q-switch"):
                yield Switch(value=a.auto_dispatch, id="auto")
                yield Label("Việc mới mặc định để agent rảnh tự nhận và chạy hết các bước")
            with Horizontal(classes="q-row"):
                yield field("Quyền của agent chạy nền", Select(
                    [("acceptEdits: sửa file + lệnh trong danh sách cho phép", "acceptEdits"),
                     ("auto: Claude tự phân loại lệnh an toàn", "auto"),
                     ("bypassPermissions: không chặn gì (chỉ dùng trong sandbox)",
                      "bypassPermissions")],
                    value=a.permission_mode, allow_blank=False, id="perm"),
                    "Không ai bấm duyệt được khi agent chạy nền; lệnh ngoài danh sách bị từ chối")
                yield field("Mỗi ticket làm ở đâu", Select(
                    [("worktree git riêng (không đụng nhau)", "worktree"),
                     ("chung thư mục office", "none")],
                    value=a.isolation, allow_blank=False, id="isolation"))
            yield Label("Công cụ agent chạy nền được dùng", classes="q-label")
            yield Static("Tích sẵn theo gợi ý từ stack/lệnh build-test/repo/Jira/DB. Skill dùng "
                         "qua tool Skill; lệnh chỉ đọc (which, stat…) luôn được phép.",
                         classes="q-hint")
            with Vertical(id="tools-box"):
                yield Static(SCANNING, id="tools-status")
                for group in TOOL_GROUPS:
                    sl: SelectionList[str] = SelectionList(id=f"tools-{group}",
                                                           classes="tools-list")
                    sl.border_title = TOOL_GROUP_TITLES[group]
                    sl.display = False
                    yield sl
            yield Button("↺ Tích theo gợi ý", id="tools-suggest")
            yield field("Quyền thêm, tự gõ (mỗi dòng một mục)",
                        TextArea(a.extra_tools, id="extra-tools"),
                        "Cho mục không có trong danh sách trên, vd: Bash(make:*), "
                        "Bash(docker compose:*)")

            yield Static("7. Kết quả", classes="q-section")
            yield field("Ghi prompt chung của office vào", Select(
                [(".office/OFFICE.md (launch tự nạp, không đụng repo)", "office"),
                 ("CLAUDE.md của repo (section riêng, cần commit để worktree có)", "claude_md")],
                value=a.prompt_target, allow_blank=False, id="target"))
            with Horizontal(classes="q-switch"):
                yield Switch(value=a.overwrite_roster, id="overwrite")
                yield Label("Ghi đè .office/roster.toml nếu đã có")
            with Horizontal(classes="q-switch"):
                yield Switch(value=self.use_claude, id="use-claude")
                yield Label("Dò MCP bằng `claude mcp list` (≈6s, gồm connector claude.ai)")

            yield Static(id="errors")
            with Horizontal(id="setup-actions"):
                yield Button("Hình thành workflow", id="submit", variant="success")
                yield Button("Hủy", id="cancel")
        yield Footer()

    def on_mount(self) -> None:
        self._sync_toggles()
        self.query_one("#project" if self.existing is None else "#name").focus()
        self._start_scan(self.initial.path)

    # ------------------------------------------------------ panel công cụ
    def _start_scan(self, path: Path) -> None:
        status = Text(SCANNING, style="#d7d700")
        if tip := random_tip():
            status.append(f"\n💡 {tip}", style="grey70")
        self.query_one("#tools-status", Static).update(status)
        self._scan(Path(path).expanduser().resolve(), self.use_claude)

    @work(thread=True, exclusive=True, group="tools-scan")
    def _scan(self, path: Path, use_claude: bool) -> None:
        try:
            found = self.discover_fn(path, use_claude=use_claude)
        except Exception as e:  # noqa: BLE001 — báo trên panel, submit sẽ dò lại
            if not get_current_worker().is_cancelled:
                self.app.call_from_thread(self._scan_failed, str(e))
            return
        if not get_current_worker().is_cancelled:
            self.app.call_from_thread(self._scanned, (path, use_claude), found)

    def _scan_failed(self, message: str) -> None:
        if not self.is_attached:    # màn hình đã đóng trong lúc dò
            return
        self.query_one("#tools-status", Static).update(
            Text(f"✗ Không dò được công cụ: {message}", style="#e04848"))

    def _scanned(self, key: tuple[Path, bool], found: Discovery) -> None:
        if not self.is_attached:    # màn hình đã đóng trong lúc dò
            return
        self.found, self._scan_key = found, key
        if self._tools_loaded:      # dò lại: giữ dấu tích của mục cũ, mục mới theo gợi ý
            self._fill_tools(self._ticked(), self._shown())
        elif self.initial.allowed_tools is not None:   # sửa office: theo cấu hình đã lưu
            self._fill_tools(self.initial.allowed_tools, None)
        else:                                          # thêm office: theo gợi ý
            self._fill_tools([], set())

    def _lists(self) -> list[SelectionList[str]]:
        return [self.query_one(f"#tools-{g}", SelectionList) for g in TOOL_GROUPS]

    def _shown(self) -> set[str]:
        return {sl.get_option_at_index(i).value for sl in self._lists()
                for i in range(sl.option_count)}

    def _ticked(self) -> list[str]:
        """Giá trị đã tích, theo thứ tự hiện trên panel."""
        out = []
        for sl in self._lists():
            chosen = set(sl.selected)
            out += [v for i in range(sl.option_count)
                    if (v := sl.get_option_at_index(i).value) in chosen]
        return out

    def _fill_tools(self, ticked: list[str], known: set[str] | None) -> None:
        """Nạp lại panel. Mục trong `known` (None = mọi mục) tích theo `ticked`, còn lại theo
        gợi ý. Mục đã tích mà không còn dò thấy vẫn hiện để không âm thầm mất quyền."""
        assert self.found is not None
        choices = tool_choices(self.answers(), self.found, selected=ticked)
        chosen = set(ticked)
        for group, sl in zip(TOOL_GROUPS, self._lists()):
            items = [c for c in choices if c.group == group]
            sl.clear_options()
            sl.add_options([Selection(Text(c.label), c.value,
                                      c.value in chosen if known is None or c.value in known
                                      else c.suggested) for c in items])
            sl.display = bool(items)
        self._tools_loaded = True
        self._update_tools_status()

    def _update_tools_status(self) -> None:
        n, k = len(self._shown()), len(self._ticked())
        self.query_one("#tools-status", Static).update(
            Text(f"{n} công cụ · đã tích {k}", style="grey70"))

    @on(SelectionList.SelectedChanged, ".tools-list")
    def tools_changed(self) -> None:
        self._update_tools_status()

    @on(Button.Pressed, "#tools-suggest")
    def tick_suggested(self) -> None:
        if self.found is None:
            self.app.notify("Chưa dò xong công cụ", severity="warning")
            return
        self._fill_tools(self._ticked(), set())

    # --------------------------------------------------------------- helpers
    def _val(self, wid: str) -> str:
        w = self.query_one(f"#{wid}")
        return w.text if isinstance(w, TextArea) else str(w.value)

    def _sync_toggles(self) -> None:
        self.query_one("#jira-box").display = self.query_one("#jira-on", Switch).value
        self.query_one("#cicd-box").display = self.query_one("#cicd-on", Switch).value

    @on(Switch.Changed, "#jira-on, #cicd-on")
    def toggled(self) -> None:
        self._sync_toggles()

    @on(Button.Pressed, "#add-repo")
    def add_repo(self) -> None:
        row = RepoRow()
        self.query_one("#repos").mount(row)
        row.call_after_refresh(lambda: row.query_one(".repo-url", Input).focus())

    @on(Button.Pressed, "#detect")
    def redetect(self) -> None:
        path = Path(self._val("path")).expanduser()
        info = detect_project(path)
        if not path.is_dir():
            self.app.notify(f"Không có thư mục {path}", severity="error")
            return
        for wid, value in (("stack", ", ".join(info.stack)), ("build", " ; ".join(info.build)),
                           ("test", " ; ".join(info.test)), ("main-branch", info.main_branch)):
            if value:
                self.query_one(f"#{wid}", Input).value = value
        have = {row.value().url for row in self.query(RepoRow)}
        for r in info.repos:
            if r.url not in have:
                self.query_one("#repos").mount(RepoRow(r))
        self.app.notify(f"Stack: {', '.join(info.stack) or 'không rõ'} · "
                        f"{len(info.repos)} git remote", timeout=4)
        self._start_scan(path)

    def answers(self) -> OfficeAnswers:
        old = self.existing
        jira = cicd = None
        if self.query_one("#jira-on", Switch).value:
            jira = JiraSpec(self._val("jira-url").strip(), self._val("jira-project").strip(),
                            self._val("jira-user").strip(), token=self._val("jira-pat"),
                            token_ref=old.jira.token_ref if old and old.jira else "")
        if self.query_one("#cicd-on", Switch).value:
            cicd = CicdSpec(self._val("cicd-kind"), self._val("cicd-url").strip(),
                            self._val("cicd-envs").strip(),
                            self.query_one("#cicd-approval", Switch).value,
                            token=self._val("cicd-pat"),
                            token_ref=old.cicd.token_ref if old and old.cicd else "")
        return OfficeAnswers(
            path=Path(self._val("path").strip() or "."), name=self._val("name").strip(),
            project=self._val("project").strip(), key=self._val("key").strip(),
            repos=[r for r in (row.value() for row in self.query(RepoRow)) if r.url],
            jira=jira, cicd=cicd, stack=self._val("stack").strip(),
            build_cmd=self._val("build").strip(), test_cmd=self._val("test").strip(),
            main_branch=self._val("main-branch").strip() or "main",
            branch_prefix=self._val("prefix").strip() or "agent/",
            docs=self._val("docs").strip(), database=self._val("database").strip(),
            dev_count=int(self._val("devs")), prompt_target=self._val("target"),
            overwrite_roster=self.query_one("#overwrite", Switch).value,
            auto_dispatch=self.query_one("#auto", Switch).value,
            permission_mode=self._val("perm"), isolation=self._val("isolation"),
            extra_tools=self._val("extra-tools").strip(),
            allowed_tools=self._ticked() if self._tools_loaded else self.initial.allowed_tools)

    # --------------------------------------------------------------- actions
    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#submit")
    def action_submit(self) -> None:
        a = self.answers()
        errors = a.validate()
        if key_taken(a.key, a.path, self.building):
            errors.append(f"Key '{a.key}' đã thuộc office khác; đặt key khác")
        box = self.query_one("#errors", Static)
        if errors:
            box.update(Text("\n".join(f"✗ {e}" for e in errors), style="bold #e04848"))
            box.scroll_visible()
            return
        box.update(Text("⏳ Đang dò công cụ trên máy và hình thành workflow…", style="#d7d700"))
        self.query_one("#submit", Button).disabled = True
        use_claude = self.query_one("#use-claude", Switch).value
        found = self.found if self._scan_key == (a.path, use_claude) else None
        self._run(a, use_claude, found)

    @work(thread=True, exclusive=True)
    def _run(self, a: OfficeAnswers, use_claude: bool, found: Discovery | None = None) -> None:
        try:
            if found is None:   # chưa dò, hoặc đã đổi thư mục / cách dò MCP
                found = self.discover_fn(a.path, use_claude=use_claude)
            result = apply_setup(a, found, self.building.source)
        except Exception as e:  # noqa: BLE001 — hiện lỗi trên form, không làm sập app
            self.app.call_from_thread(self._failed, str(e))
            return
        self.app.call_from_thread(self._done, result, found)

    def _failed(self, message: str) -> None:
        self.query_one("#errors", Static).update(Text(f"✗ {message}", style="bold #e04848"))
        self.query_one("#submit", Button).disabled = False

    def _done(self, result: SetupResult, found: Discovery) -> None:
        self.app.push_screen(SetupResultScreen(result, found), lambda _: self.dismiss(result))


class SetupResultScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,enter", "close", "Về tòa nhà")]

    def __init__(self, result: SetupResult, found: Discovery) -> None:
        super().__init__()
        self.result = result
        self.found = found

    def compose(self) -> ComposeResult:
        r, d = self.result, self.found
        t = Text()
        t.append("Workflow\n", style="bold #00d7d7")
        t.append(" → ".join(f"{s.label}[{','.join(s.roles)}]" for s in r.roster.stages) + "\n",
                 style="grey85")
        t.append("Nhân sự: " + ", ".join(f"{n}({pid})" for pid, n, _, _ in r.roster.people)
                 + "\n\n", style="grey70")
        t.append("Công cụ dò được\n", style="bold #00d7d7")
        t.append(f"{len(d.mcp)} MCP · {len(d.cli)} CLI · {len(d.skills)} skill\n", style="grey85")
        connected = [m.name for m in d.mcp if m.status in ("connected", "configured")]
        if connected:
            t.append("MCP: " + ", ".join(connected) + "\n", style="grey62")
        t.append("\nĐã ghi\n", style="bold #00d7d7")
        for label, path in r.files:
            t.append(f" • {label}: ", style="bold")
            t.append(f"{escape(str(path))}\n", style="grey70")
        for note in r.notes:
            t.append(f"\n⚠ {note}", style="#d7d700")
        first = r.roster.people[0][0]
        t.append("\n\nGiao việc: ", style="bold")
        t.append("vào phòng, bấm n", style="#3fbf3f")
        t.append(" (agent rảnh tự nhận và chạy hết workflow)", style="grey62")
        t.append("\nHoặc tự mở phiên một agent: ", style="bold")
        t.append(f"agents-office launch {first} --office {r.entry.key}", style="#3fbf3f")
        with Vertical(id="result-box"):
            yield Static(t)
            yield Static("Enter / Esc: về tòa nhà", classes="q-hint")

    def on_mount(self) -> None:
        self.query_one("#result-box").border_title = f"✔ Đã thiết lập {self.result.entry.name}"

    def action_close(self) -> None:
        self.dismiss(None)
