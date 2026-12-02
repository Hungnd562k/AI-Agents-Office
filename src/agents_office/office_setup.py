"""Thiết lập một office từ câu trả lời của giám đốc.

Câu trả lời (repo, Jira, CI/CD, stack…) + công cụ dò được trên máy → bốn file:

  <path>/.office/office.toml   cấu hình: mọi endpoint, KHÔNG chứa token (chỉ tham chiếu)
  <path>/.office/roster.toml   workflow: role, nhân sự, stage, việc từng stage
  <path>/.office/OFFICE.md     prompt chung của office (hoặc một section trong CLAUDE.md)
  ~/.config/agents-office/secrets.toml   token (quyền 600), tách khỏi repo

Prompt được sinh tất định (không timestamp, danh sách có thứ tự) và đặt TRƯỚC prompt
theo role khi `launch`, nên mọi agent của cùng office dùng chung một tiền tố → prompt cache.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from agents_office.building import (Building, OfficeEntry, default_building_path, load_building,
                                    save_building, slug)
from agents_office.discovery import CLI_TOOLS, Discovery, Tool
from agents_office.models import Role, Stage
from agents_office.roster import DEFAULT_ROSTER_PATH, Roster

OFFICE_DIR = Path(".office")
CONFIG_NAME = "office.toml"
PROMPT_NAME = "OFFICE.md"
ROSTER_GENERATED = "roster.generated.toml"
CLAUDE_MD_BEGIN = "<!-- agents-office:begin -->"
CLAUDE_MD_END = "<!-- agents-office:end -->"
CICD_KINDS = ("GitLab CI", "GitHub Actions", "Jenkins", "Azure DevOps", "Khác")
PROMPT_TARGETS = ("office", "claude_md")
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions")
ISOLATIONS = ("worktree", "none")
ROSTER_HEADER = "# Sinh bởi agents-office từ câu trả lời thiết lập office."


# =============================================================== câu trả lời
@dataclass
class RepoSpec:
    url: str
    note: str = ""          # BE / FE / tên service…
    token: str = ""         # PAT vừa nhập, "$ENV" để tham chiếu biến môi trường, rỗng = không có
    token_ref: str = ""     # tham chiếu đã lưu (secret:… / env:…)


@dataclass
class JiraSpec:
    url: str
    project: str = ""
    user: str = ""
    token: str = ""
    token_ref: str = ""


@dataclass
class CicdSpec:
    kind: str
    url: str = ""
    environments: str = "dev → test → prod"
    prod_needs_approval: bool = True
    token: str = ""
    token_ref: str = ""


@dataclass
class OfficeAnswers:
    path: Path
    name: str
    project: str
    key: str = ""
    repos: list[RepoSpec] = field(default_factory=list)
    jira: JiraSpec | None = None
    cicd: CicdSpec | None = None
    stack: str = ""
    build_cmd: str = ""
    test_cmd: str = ""
    main_branch: str = "main"
    branch_prefix: str = "agent/"
    docs: str = ""          # link tài liệu nghiệp vụ / Confluence, mỗi dòng một link
    database: str = ""      # loại DB agent được đọc (chỉ đọc), rỗng = không dùng
    dev_count: int = 2
    prompt_target: str = "office"
    overwrite_roster: bool = False
    auto_dispatch: bool = True          # ticket mới mặc định để bộ điều phối tự chạy
    permission_mode: str = "acceptEdits"  # quyền của agent chạy nền (không ai bấm duyệt)
    isolation: str = "worktree"         # mỗi ticket một worktree riêng
    extra_tools: str = ""               # quyền thêm, mỗi dòng một mục (vd Bash(make:*))
    allowed_tools: list[str] | None = None  # tích ở panel công cụ; None = chưa chọn → gợi ý

    def __post_init__(self) -> None:
        self.path = Path(self.path).expanduser().resolve()
        self.key = self.key or slug(self.name or self.path.name)

    def validate(self) -> list[str]:
        errors = []
        if not self.path.is_dir():
            errors.append(f"Thư mục gốc không tồn tại: {self.path}")
        if not self.name.strip():
            errors.append("Cần tên văn phòng")
        if not self.project.strip():
            errors.append("Cần mô tả văn phòng làm dự án gì")
        if self.jira and not self.jira.url.strip():
            errors.append("Đã bật Jira thì cần URL Jira")
        if self.cicd and self.cicd.kind not in CICD_KINDS:
            errors.append(f"Nền tảng CI/CD phải là một trong: {', '.join(CICD_KINDS)}")
        if self.prompt_target not in PROMPT_TARGETS:
            errors.append(f"Nơi ghi prompt phải là {' / '.join(PROMPT_TARGETS)}")
        for r in self.repos:
            if r.url and not looks_like_repo(r.url):
                errors.append(f"URI repo không hợp lệ: {r.url}")
        if self.permission_mode not in PERMISSION_MODES:
            errors.append(f"Chế độ quyền phải là {' / '.join(PERMISSION_MODES)}")
        if self.isolation not in ISOLATIONS:
            errors.append(f"Cách cô lập phải là {' / '.join(ISOLATIONS)}")
        if not 1 <= self.dev_count <= 4:
            errors.append("Số DEV từ 1 đến 4")
        if self.allowed_tools is not None and not self.allowed_tools:
            errors.append("Chọn ít nhất một công cụ cho agent chạy nền")
        return errors


def looks_like_repo(url: str) -> bool:
    return bool(re.match(r"^(https?://|ssh://|git@[\w.-]+:|file://|/|~)", url.strip()))


def sanitize_url(url: str) -> str:
    """Bỏ user:password@ trong URL (token hay bị nhét vào remote)."""
    url = url.strip()
    if not url.startswith(("http://", "https://", "ssh://")):
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    if parts.scheme == "ssh" and parts.username:  # ssh://git@host: user không phải bí mật
        host = f"{parts.username}@{host}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


# ============================================================ dò project
STACK_MARKERS: list[tuple[str, str, str, str]] = [
    # (file/glob, stack, build, test)
    ("uv.lock", "Python (uv)", "uv sync", "uv run pytest"),
    ("pyproject.toml", "Python", "pip install -e .", "pytest"),
    ("angular.json", "Angular", "npm run build", "npm test"),
    ("package.json", "Node.js", "npm run build", "npm test"),
    ("*.sln", ".NET", "dotnet build", "dotnet test"),
    ("*.csproj", ".NET", "dotnet build", "dotnet test"),
    ("pom.xml", "Java (Maven)", "mvn -q package -DskipTests", "mvn test"),
    ("build.gradle*", "Java (Gradle)", "./gradlew build -x test", "./gradlew test"),
    ("go.mod", "Go", "go build ./...", "go test ./..."),
    ("Cargo.toml", "Rust", "cargo build", "cargo test"),
]


@dataclass
class ProjectInfo:
    stack: list[str] = field(default_factory=list)
    build: list[str] = field(default_factory=list)
    test: list[str] = field(default_factory=list)
    repos: list[RepoSpec] = field(default_factory=list)
    main_branch: str = ""


def _git(args: list[str], cwd: Path) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def detect_project(path: Path) -> ProjectInfo:
    """Đoán stack, lệnh build/test, remote git, nhánh chính. Xét thư mục gốc và thư mục con
    cấp 1 (bộ service thường gồm nhiều repo đặt cạnh nhau)."""
    path = Path(path).expanduser().resolve()
    info = ProjectInfo()
    if not path.is_dir():
        return info
    dirs = [path] + sorted(d for d in path.iterdir()
                           if d.is_dir() and not d.name.startswith(".")
                           and d.name not in ("node_modules", "venv", "bin", "obj", "dist"))
    for d in dirs:
        rel = "" if d == path else d.name
        for pattern, stack, build, test in STACK_MARKERS:
            if any(d.glob(pattern)):
                if stack not in info.stack:
                    info.stack.append(stack)
                prefix = f"(cd {rel} && " if rel else ""
                suffix = ")" if rel else ""
                info.build.append(f"{prefix}{build}{suffix}")
                info.test.append(f"{prefix}{test}{suffix}")
                break  # một stack chính cho mỗi thư mục
        if (d / ".git").exists():
            url = _git(["remote", "get-url", "origin"], d)
            if url:
                info.repos.append(RepoSpec(sanitize_url(url), note=rel))
            if not info.main_branch:
                head = _git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], d)
                info.main_branch = (head.split("/", 1)[1] if "/" in head
                                    else _git(["branch", "--show-current"], d))
    return info


# ================================================================= token
def secrets_path() -> Path:
    return default_building_path().parent / "secrets.toml"


def _toml(value: str) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


def load_secrets() -> dict[str, dict[str, str]]:
    try:
        return tomllib.loads(secrets_path().read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def save_secrets(data: dict[str, dict[str, str]]) -> Path:
    path = secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Token của các office (agents-office). Không commit, không chia sẻ file này."]
    for office in sorted(data):
        lines += ["", f"[{_toml(office)}]"]
        lines += [f"{_toml(k)} = {_toml(v)}" for k, v in sorted(data[office].items())]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)
    return path


def store_token(store: dict, office: str, name: str, token: str, existing: str = "") -> str:
    """Trả về tham chiếu lưu trong office.toml. `$VAR` → env:VAR; rỗng → giữ tham chiếu cũ."""
    token = token.strip()
    if not token:
        return existing
    if re.fullmatch(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", token):
        return "env:" + token.strip("${}")
    store.setdefault(office, {})[name] = token
    return f"secret:{office}/{name}"


def resolve_token(ref: str, secrets: dict | None = None,
                  environ: dict[str, str] | None = None) -> str | None:
    environ = os.environ if environ is None else environ
    if ref.startswith("env:"):
        return environ.get(ref[4:])
    if ref.startswith("secret:"):
        office, _, name = ref[7:].partition("/")
        secrets = load_secrets() if secrets is None else secrets
        return (secrets.get(office) or {}).get(name)
    return None


# ========================================================= cấu hình office
def token_env_names(answers: OfficeAnswers) -> dict[str, str]:
    """Tên biến môi trường agent dùng cho từng token (theo thứ tự repo)."""
    names = {}
    for i, r in enumerate(answers.repos):
        if r.token_ref:
            names[f"repo.{i}"] = f"OFFICE_REPO_{i}_TOKEN"
    if answers.jira and answers.jira.token_ref:
        names["jira"] = "OFFICE_JIRA_TOKEN"
    if answers.cicd and answers.cicd.token_ref:
        names["cicd"] = "OFFICE_CICD_TOKEN"
    return names


def extra_tool_list(a: OfficeAnswers) -> list[str]:
    return [x.strip() for x in re.split(r"[\n,]", a.extra_tools) if x.strip()]


def dump_config(a: OfficeAnswers, allowed_tools: list[str] | None = None) -> str:
    t = _toml
    lines = ["# Sinh bởi agents-office (phím a ở tòa nhà). Token không nằm ở đây, chỉ có tham chiếu.",
             "", "[office]", f"key = {t(a.key)}", f"name = {t(a.name)}",
             f"project = {t(a.project)}", f"path = {t(str(a.path))}",
             f"stack = {t(a.stack)}", f"build = {t(a.build_cmd)}", f"test = {t(a.test_cmd)}",
             f"main_branch = {t(a.main_branch)}", f"branch_prefix = {t(a.branch_prefix)}",
             f"docs = {t(a.docs)}", f"database = {t(a.database)}",
             f"dev_count = {a.dev_count}", f"prompt_target = {t(a.prompt_target)}"]
    for r in a.repos:
        lines += ["", "[[repos]]", f"url = {t(r.url)}", f"note = {t(r.note)}",
                  f"token = {t(r.token_ref)}"]
    if a.jira:
        j = a.jira
        lines += ["", "[jira]", f"url = {t(j.url)}", f"project = {t(j.project)}",
                  f"user = {t(j.user)}", f"token = {t(j.token_ref)}"]
    if a.cicd:
        c = a.cicd
        lines += ["", "[cicd]", f"kind = {t(c.kind)}", f"url = {t(c.url)}",
                  f"environments = {t(c.environments)}",
                  f"prod_needs_approval = {str(c.prod_needs_approval).lower()}",
                  f"token = {t(c.token_ref)}"]
    arr = lambda xs: "[" + ", ".join(t(x) for x in xs) + "]"  # noqa: E731
    lines += ["", "# Bộ điều phối: agent rảnh tự nhận ticket, chạy nền bằng `claude -p`.",
              "[dispatch]", f"auto = {str(a.auto_dispatch).lower()}",
              f"permission_mode = {t(a.permission_mode)}", f"isolation = {t(a.isolation)}",
              f"extra_tools = {arr(extra_tool_list(a))}",
              "# Chọn ở panel công cụ (phím e); mục tự gõ để ở extra_tools.",
              f"allowed_tools = {arr(allowed_tools or [])}"]
    return "\n".join(lines) + "\n"


def load_config(path: Path) -> OfficeAnswers | None:
    """Đọc lại <path>/.office/office.toml để sửa câu trả lời (token chỉ còn tham chiếu)."""
    f = Path(path) / OFFICE_DIR / CONFIG_NAME
    try:
        d = tomllib.loads(f.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    o = d.get("office", {})
    jira = d.get("jira")
    cicd = d.get("cicd")
    dp = d.get("dispatch", {})
    extras = set(dp.get("extra_tools", []))
    allowed = ([x for x in dp["allowed_tools"] if x not in extras]
               if isinstance(dp.get("allowed_tools"), list) else None)
    allowed = allowed or None   # cấu hình cũ `allowed_tools = []` → dùng gợi ý
    return OfficeAnswers(
        path=Path(o.get("path") or path), name=o.get("name", ""), project=o.get("project", ""),
        key=o.get("key", ""),
        repos=[RepoSpec(r.get("url", ""), r.get("note", ""), token_ref=r.get("token", ""))
               for r in d.get("repos", [])],
        jira=JiraSpec(jira.get("url", ""), jira.get("project", ""), jira.get("user", ""),
                      token_ref=jira.get("token", "")) if jira else None,
        cicd=CicdSpec(cicd.get("kind", "Khác"), cicd.get("url", ""),
                      cicd.get("environments", ""), bool(cicd.get("prod_needs_approval", True)),
                      token_ref=cicd.get("token", "")) if cicd else None,
        stack=o.get("stack", ""), build_cmd=o.get("build", ""), test_cmd=o.get("test", ""),
        main_branch=o.get("main_branch", "main"), branch_prefix=o.get("branch_prefix", "agent/"),
        docs=o.get("docs", ""), database=o.get("database", ""),
        dev_count=int(o.get("dev_count", 2)), prompt_target=o.get("prompt_target", "office"),
        auto_dispatch=bool(dp.get("auto", True)),
        permission_mode=dp.get("permission_mode", "acceptEdits"),
        isolation=dp.get("isolation", "worktree"),
        extra_tools="\n".join(dp.get("extra_tools", [])), allowed_tools=allowed)


def launch_env(office_dir: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Biến môi trường cho phiên agent: URL (công khai) + token (bí mật) của office.

    Thêm cả tên quen thuộc của CLI (GITLAB_TOKEN, GH_TOKEN, JIRA_API_TOKEN) nếu máy chưa đặt.
    """
    environ = os.environ if environ is None else environ
    a = load_config(Path(office_dir).parent)
    if a is None:
        return {}
    secrets = load_secrets()
    env: dict[str, str] = {}

    def put(name: str, ref: str, *aliases: str) -> None:
        value = resolve_token(ref, secrets, environ) if ref else None
        if value:
            env[name] = value
            for alias in aliases:
                if alias not in environ:
                    env.setdefault(alias, value)

    for i, r in enumerate(a.repos):
        host = r.url.lower()
        aliases = ("GITLAB_TOKEN",) if "gitlab" in host else ("GH_TOKEN",) if "github" in host else ()
        put(f"OFFICE_REPO_{i}_TOKEN", r.token_ref, *aliases)
    if a.jira:
        env["OFFICE_JIRA_URL"] = a.jira.url
        put("OFFICE_JIRA_TOKEN", a.jira.token_ref, "JIRA_API_TOKEN")
    if a.cicd:
        if a.cicd.url:
            env["OFFICE_CICD_URL"] = a.cicd.url
        put("OFFICE_CICD_TOKEN", a.cicd.token_ref)
    return env


# ============================================================== workflow
PEOPLE = {"lead": ["An"], "analyst": ["Giang"], "dev": ["Bình", "Châu", "Khoa", "Linh"],
          "reviewer": ["Dũng"], "tester": ["Hà"], "release": ["Long"], "reporter": ["Mai"]}
IDS = {"lead": "lead", "analyst": "analyst", "reviewer": "rev", "tester": "test",
       "release": "release", "reporter": "jira"}


def tool_names(tools: list[Tool], limit: int = 4) -> str:
    ranked = sorted(tools, key=lambda t: ({"mcp": 0, "skill": 1, "cli": 2}[t.kind], t.name))
    return ", ".join(f"{t.name} ({t.kind})" for t in ranked[:limit])


def jira_tools(d: Discovery) -> list[Tool]:
    return [t for t in d.by_category("issue") if t.kind != "skill" or "jira" in t.name]


def vcs_tools(a: OfficeAnswers, d: Discovery) -> list[Tool]:
    hosts = " ".join(r.url.lower() for r in a.repos)
    if a.cicd:
        hosts += " " + a.cicd.kind.lower()
    cats = [c for c in ("gitlab", "github") if c in hosts]
    return [t for c in cats for t in d.by_category(c)]


DB_CLIENTS = {"sqlcmd": ("sql server", "mssql"), "psql": ("postgres",), "mysql": ("mysql", "mariadb"),
              "mongosh": ("mongo",), "redis-cli": ("redis",)}


def db_tools(a: OfficeAnswers, d: Discovery) -> list[Tool]:
    """Công cụ DB, bỏ client CLI không khớp loại DB đã khai (vd psql cho SQL Server)."""
    kind = a.database.lower()
    return [t for t in d.by_category("db")
            if t.kind != "cli" or any(k in kind for k in DB_CLIENTS.get(t.name, ()))]


def gaps(a: OfficeAnswers, d: Discovery) -> list[str]:
    """Công cụ còn thiếu so với câu trả lời: gợi ý cài thêm để agent tự làm được."""
    out = []
    hosts = " ".join(r.url.lower() for r in a.repos) + " " + (a.cicd.kind.lower() if a.cicd else "")
    if "gitlab" in hosts and not d.has("gitlab"):
        out.append("Repo/CI trên GitLab nhưng máy chưa có `glab` hay MCP GitLab: agent không tự "
                   "tạo MR/xem pipeline được (cài glab hoặc thêm MCP GitLab)")
    if "github" in hosts and not d.has("github"):
        out.append("Repo trên GitHub nhưng chưa có `gh` hay MCP GitHub")
    if a.jira and not jira_tools(d):
        out.append("Đã bật Jira nhưng chưa có MCP/CLI Jira: agent sẽ gọi REST API bằng curl")
    if a.database and not db_tools(a, d):
        out.append(f"Chưa có client/MCP cho {a.database}")
    if a.repos and "git" not in d.cli_names():
        out.append("Chưa có `git` trên PATH")
    return out


SAFE_SHELL = ("git", "ls", "cat", "head", "tail", "wc", "find", "grep", "rg", "diff", "jq",
              "mkdir", "cd", "pwd", "echo", "sort", "uniq")
MCP_CATEGORIES = ("code_index", "docs", "github", "gitlab", "review")


def mcp_tool_prefix(name: str) -> str:
    """Tên MCP server → tiền tố tool của Claude Code ("claude.ai Atlassian" → mcp__claude_ai_Atlassian)."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", name)


def command_heads(cmd: str) -> list[str]:
    """Lệnh đầu của từng đoạn: "(cd api && dotnet test) ; npm test" → [cd, dotnet, npm]."""
    heads = []
    for part in re.split(r"&&|\|\||[;|()]", cmd):
        words = part.split()
        if words and re.fullmatch(r"[\w.+-]+", words[0]):
            heads.append(words[0])
    return heads


def default_allowed_tools(a: OfficeAnswers, d: Discovery) -> list[str]:
    """Quyền cho agent chạy nền (`claude -p` không hỏi duyệt được ai).

    Đủ để đọc/sửa code trong worktree, build, test, commit và gọi MCP của dự án; không gồm
    deploy (docker/kubectl), trình duyệt hay Google Drive. Thêm bằng extra_tools."""
    shell = list(SAFE_SHELL)
    for cmd in (a.build_cmd, a.test_cmd):
        shell += command_heads(cmd)
    clis = d.cli_names()
    hosts = " ".join(r.url.lower() for r in a.repos) + (a.cicd.kind.lower() if a.cicd else "")
    shell += [c for c, host in (("glab", "gitlab"), ("gh", "github")) if c in clis and host in hosts]
    if a.database:
        shell += [t.name for t in db_tools(a, d) if t.kind == "cli"]
    tools = ["Read", "Edit", "Write", "Glob", "Grep", "NotebookEdit", "TodoWrite", "Skill"]
    tools += [f"Bash({c}:*)" for c in dict.fromkeys(shell)]
    cats = list(MCP_CATEGORIES) + (["issue"] if a.jira else []) + (["db"] if a.database else [])
    for t in d.mcp:
        if t.status in ("connected", "configured") and set(t.categories) & set(cats) \
                and "google" not in t.name.lower():
            tools.append(mcp_tool_prefix(t.name))
    return list(dict.fromkeys([*tools, *extra_tool_list(a)]))


# ======================================================= panel chọn công cụ
BUILTIN_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "NotebookEdit", "TodoWrite", "Skill",
                 "WebFetch", "WebSearch")
TOOL_GROUPS = ("builtin", "shell", "mcp")


@dataclass(frozen=True)
class ToolChoice:
    value: str        # "Read" | "Bash(git:*)" | "mcp__codegraph"
    label: str        # "Read" | "git — Git" | "codegraph (stdio · connected)"
    group: str        # "builtin" | "shell" | "mcp"
    suggested: bool


def tool_group(value: str) -> str:
    return "shell" if value.startswith("Bash(") else "mcp" if value.startswith("mcp__") \
        else "builtin"


def suggested_tools(a: OfficeAnswers, d: Discovery) -> list[str]:
    """Công cụ tích sẵn ở panel: quyền mặc định, không gồm mục tự gõ ở extra_tools."""
    extras = set(extra_tool_list(a))
    return [t for t in default_allowed_tools(a, d) if t not in extras]


def tool_choices(a: OfficeAnswers, d: Discovery,
                 selected: Iterable[str] = ()) -> list[ToolChoice]:
    """Ứng viên cho panel: built-in, lệnh shell (an toàn + build/test + CLI dò được), MCP dùng
    được. Mục trong `selected` mà không còn dò thấy vẫn được giữ (không âm thầm mất quyền)."""
    from agents_office.dispatch import READONLY_SHELL  # luôn được phép, không cần liệt kê

    suggested = set(suggested_tools(a, d))
    extras = set(extra_tool_list(a))
    cli_detail = {t.name: t.detail for t in d.cli}
    items: list[tuple[str, str, str]] = [(t, t, "builtin") for t in BUILTIN_TOOLS]
    others = {*cli_detail, *(c for cmd in (a.build_cmd, a.test_cmd) for c in command_heads(cmd))}
    shell = [*SAFE_SHELL, *sorted(others - set(SAFE_SHELL))]
    for c in dict.fromkeys(shell):
        if c not in READONLY_SHELL:
            detail = cli_detail.get(c) or CLI_TOOLS.get(c, "")
            items.append((f"Bash({c}:*)", f"{c} — {detail}" if detail else c, "shell"))
    for t in sorted(d.mcp, key=lambda t: t.name.lower()):
        if t.status in ("connected", "configured"):
            extra = " · ".join(x for x in (t.detail, t.status) if x)
            items.append((mcp_tool_prefix(t.name), f"{t.name} ({extra})", "mcp"))
    items += [(v, v, tool_group(v)) for v in selected if v not in extras]
    unique: dict[str, tuple[str, str]] = {}
    for v, label, g in items:
        unique.setdefault(v, (label, g))
    out = [ToolChoice(v, label, g, v in suggested) for v, (label, g) in unique.items()]
    return sorted(out, key=lambda c: TOOL_GROUPS.index(c.group))  # sort ổn định


def final_allowed_tools(a: OfficeAnswers, d: Discovery) -> list[str]:
    """Danh sách ghi vào office.toml: lựa chọn ở panel (hoặc gợi ý) + extra_tools."""
    if a.allowed_tools is None:
        return default_allowed_tools(a, d)
    return list(dict.fromkeys([*a.allowed_tools, *extra_tool_list(a)]))


def needs_analysis(a: OfficeAnswers, d: Discovery) -> bool:
    return bool(a.jira or len(a.repos) > 1 or a.database or d.has("code_index"))


def build_workflow(a: OfficeAnswers, d: Discovery) -> Roster:
    """Sinh đội hình + pipeline từ câu trả lời và công cụ có trên máy."""
    jt, vt = jira_tools(d), vcs_tools(a, d)
    index, docs, db = d.by_category("code_index"), d.by_category("docs"), db_tools(a, d)
    browser = d.by_category("browser")
    build = a.build_cmd or "lệnh build của project"
    test = a.test_cmd or "test suite của project"
    branch = f"{a.branch_prefix}<ticket>"

    lead = ["Làm rõ yêu cầu, chia việc thành bước nhỏ có thể kiểm chứng",
            "Chốt contract/interface trước khi giao code",
            f"Tích hợp các nhánh {branch} vào {a.main_branch}, cập nhật docs"]
    if a.jira:
        lead.insert(0, f"Đọc ticket Jira {a.jira.project or ''} ".rstrip()
                    + (f" qua {tool_names(jt, 2)}" if jt else " qua REST API Jira (curl + $OFFICE_JIRA_TOKEN)"))
    analyst = ["Tái hiện lỗi / khoanh vùng code liên quan, nêu nguyên nhân gốc có bằng chứng"]
    if index:
        analyst.append(f"Dùng chỉ mục code: {tool_names(index)}")
    if docs or a.docs:
        analyst.append("Đối chiếu tài liệu nghiệp vụ" + (f": {tool_names(docs, 3)}" if docs else ""))
    if a.database:
        analyst.append(f"Truy vấn {a.database} CHỈ ĐỌC" + (f" ({tool_names(db, 3)})" if db else ""))
    dev = [f"Sửa code trong thư mục hiện tại (worktree riêng của ticket, nhánh {branch}); "
           "commit lên nhánh đó, thay đổi nhỏ và tập trung",
           f"Build: `{build}`; test: `{test}` phải xanh trước khi báo xong",
           "Code nhập nhằng so với spec thì ask_director, không đoán"]
    reviewer = ["Đọc diff tìm bug, case biên, chỗ thiếu test; ghi nhận xét kèm file:line",
                "Không tự sửa code"]
    review_tools = d.by_category("review") + vt
    if review_tools:
        reviewer.append(f"Công cụ review: {tool_names(review_tools)}")
    tester = ["Lập kịch bản test từ yêu cầu trước khi xem diff",
              f"Chạy `{test}` và test thật trên app; kết luận PASS/FAIL kèm evidence (report_qc)"]
    if browser:
        tester.append(f"Test giao diện bằng {tool_names(browser, 2)}")

    roles = {
        "lead": Role("lead", "LEAD", "Điều phối / Tech Lead", "#d75fd7", tuple(lead)),
        "dev": Role("dev", "DEV", f"Lập trình viên {a.stack}".strip(), "#3a96ff", tuple(dev)),
        "reviewer": Role("reviewer", "REVIEW", "Review code", "#00d7d7", tuple(reviewer)),
        "tester": Role("tester", "QC", "Kiểm thử độc lập", "#ffaf00", tuple(tester)),
    }
    stages = [Stage("intake", "Tiếp nhận", ("lead",))]
    tasks = {("intake", "lead"): "Làm rõ yêu cầu, chia bước"}
    if needs_analysis(a, d):
        roles["analyst"] = Role("analyst", "ANALYST", "Phân tích nguyên nhân", "#af87ff",
                                tuple(analyst))
        stages.append(Stage("analyze", "Phân tích", ("analyst",)))
        tasks[("analyze", "analyst")] = "Khoanh vùng code, nguyên nhân gốc"
    stages += [Stage("build", "Code", ("dev",)), Stage("review", "Review", ("reviewer",)),
               Stage("test", "QC", ("tester",))]
    tasks.update({("build", "dev"): "Code + test trong worktree",
                  ("review", "reviewer"): "Review diff", ("test", "tester"): "Test độc lập"})
    if a.cicd:
        c = a.cicd
        ci_tools = vt + d.by_category("ci") + d.by_category("container")
        release = [f"Tạo MR/PR từ nhánh agent vào {a.main_branch}, theo dõi pipeline {c.kind}",
                   f"Đẩy lần lượt qua môi trường: {c.environments}"]
        if c.prod_needs_approval:
            release.append("Môi trường prod: BẮT BUỘC ask_director trước khi deploy")
        if ci_tools:
            release.append(f"Công cụ: {tool_names(ci_tools)}")
        roles["release"] = Role("release", "RELEASE", f"Release qua {c.kind}", "#5fd75f",
                                tuple(release))
        stages.append(Stage("release", "Release", ("release",)))
        tasks[("release", "release")] = f"MR + pipeline {c.kind}"
    if a.jira:
        report = ["Comment kết quả + evidence (commit, MR, kết quả test) lên ticket Jira",
                  "Chuyển trạng thái ticket theo workflow Jira của dự án"]
        if jt:
            report.append(f"Công cụ: {tool_names(jt, 3)}")
        roles["reporter"] = Role("reporter", "JIRA", "Cập nhật Jira", "#87afd7", tuple(report))
        stages.append(Stage("report", "Jira", ("reporter",)))
        tasks[("report", "reporter")] = "Comment evidence lên Jira"
    stages.append(Stage("close", "Đóng", ("lead",)))
    tasks[("close", "lead")] = "Tích hợp, dọn worktree, đóng ticket"

    order = [r for st in stages for r in st.roles]
    roles = {k: roles[k] for k in sorted(roles, key=order.index)}
    rooms = {"lead": "Phòng Điều phối", "analyst": "Phòng Phân tích", "dev": "Khu Dev",
             "reviewer": "Review & QC", "tester": "Review & QC", "release": "Release & Jira",
             "reporter": "Release & Jira"}
    people: list[tuple[str, str, str, str]] = []
    for key in roles:
        if key == "dev":
            for i in range(a.dev_count):
                people.append((f"dev{i + 1}", PEOPLE["dev"][i], "dev", rooms["dev"]))
        else:
            people.append((IDS[key], PEOPLE[key][0], key, rooms[key]))
    return Roster(roles=roles, people=tuple(people), stages=tuple(stages), tasks=tasks,
                  name=f"{a.name} workflow")


def dump_roster(r: Roster) -> str:
    t = _toml
    lines = [f"{ROSTER_HEADER} Sửa tay thì bỏ dòng này để lần thiết lập sau không ghi đè.",
             f"name = {t(r.name)}"]
    for role in r.roles.values():
        duties = ",\n".join(f"  {t(d)}" for d in role.duties)
        lines += ["", "[[roles]]", f"key = {t(role.key)}", f"label = {t(role.label)}",
                  f"title = {t(role.title)}", f"color = {t(role.color)}",
                  f"duties = [\n{duties},\n]" if role.duties else "duties = []"]
    for pid, name, role, room in r.people:
        lines += ["", "[[people]]", f"id = {t(pid)}", f"name = {t(name)}", f"role = {t(role)}",
                  f"room = {t(room)}"]
    for s in r.stages:
        roles = ", ".join(t(x) for x in s.roles)
        lines += ["", "[[stages]]", f"key = {t(s.key)}", f"label = {t(s.label)}",
                  f"roles = [{roles}]"]
    by_stage: dict[str, list[tuple[str, str]]] = {}
    for (stage, role), text in r.tasks.items():
        by_stage.setdefault(stage, []).append((role, text))
    for stage, items in by_stage.items():
        lines += ["", f"[tasks.{stage}]"] + [f"{role} = {t(text)}" for role, text in items]
    return "\n".join(lines) + "\n"


# ================================================================ prompt
def _tool_line(t: Tool) -> str:
    extra = ", ".join(x for x in (t.scope, t.detail if t.kind == "mcp" else "", t.status) if x)
    return f"- `{t.name}`" + (f" ({extra})" if extra else "")


def render_prompt(a: OfficeAnswers, d: Discovery, roster: Roster) -> str:
    envs = token_env_names(a)
    out = [f"# Văn phòng {a.name}", "",
           "Tài liệu chung cho mọi agent của văn phòng này (sinh bởi agents-office từ "
           "`.office/office.toml`; sửa câu trả lời rồi sinh lại, đừng sửa tay).", "",
           "## Dự án", a.project.strip(), "",
           f"- Thư mục gốc: `{a.path}`"]
    if a.stack:
        out.append(f"- Stack: {a.stack}")
    if a.build_cmd:
        out.append(f"- Build: `{a.build_cmd}`")
    if a.test_cmd:
        out.append(f"- Test: `{a.test_cmd}`")
    out.append(f"- Nhánh chính `{a.main_branch}`; mỗi agent làm trên nhánh "
               f"`{a.branch_prefix}<agent>/<ticket>` trong worktree riêng")

    if a.repos:
        out += ["", "## Repositories", "", "| Repo | Ghi chú | Token |", "| --- | --- | --- |"]
        for i, r in enumerate(a.repos):
            tok = f"`${envs[f'repo.{i}']}`" if f"repo.{i}" in envs else "—"
            out.append(f"| {r.url} | {r.note or '—'} | {tok} |")
    if a.jira:
        j = a.jira
        out += ["", "## Jira", f"- URL: {j.url}"]
        if j.project:
            out.append(f"- Project key: `{j.project}`")
        if j.user:
            out.append(f"- Tài khoản: {j.user}")
        if "jira" in envs:
            out.append(f"- Token: biến môi trường `${envs['jira']}` (URL trong `$OFFICE_JIRA_URL`)")
        jt = jira_tools(d)
        out.append("- Công cụ: " + (tool_names(jt, 4) + "; ưu tiên MCP" if jt
                                    else "chưa có MCP/CLI Jira, dùng REST API bằng curl"))
    if a.cicd:
        c = a.cicd
        out += ["", "## CI/CD", f"- Nền tảng: {c.kind}"]
        if c.url:
            out.append(f"- Pipeline: {c.url}")
        out.append(f"- Môi trường: {c.environments}")
        if c.prod_needs_approval:
            out.append("- Deploy prod cần giám đốc duyệt: gọi `ask_director` trước, không tự deploy")
        if "cicd" in envs:
            out.append(f"- Token: `${envs['cicd']}`")
    if a.docs.strip():
        out += ["", "## Tài liệu nghiệp vụ"] + [f"- {x.strip()}" for x in a.docs.splitlines()
                                              if x.strip()]
    if a.database:
        out += ["", "## Database", f"- {a.database}: chỉ được ĐỌC. Thay đổi dữ liệu/schema "
                "phải viết thành migration và hỏi giám đốc."]

    out += ["", "## Workflow", ""]
    for i, st in enumerate(roster.stages, 1):
        who = ", ".join(roster.roles[r].label for r in st.roles if r in roster.roles)
        task = "; ".join(roster.tasks[(st.key, r)] for r in st.roles if (st.key, r) in roster.tasks)
        out.append(f"{i}. **{st.label}** ({who})" + (f": {task}" if task else ""))

    out += ["", "## Vai trò"]
    for role in roster.roles.values():
        staff = ", ".join(f"{n} `{pid}`" for pid, n, r, _ in roster.people if r == role.key)
        out += ["", f"### {role.label} · {role.title} ({staff})"]
        out += [f"- {duty}" for duty in role.duties]

    missing = gaps(a, d)
    if missing:
        out += ["", "## Công cụ còn thiếu"] + [f"- {g}" for g in missing]

    out += ["", "## Công cụ có trên máy"]
    if d.mcp:
        out += ["", "### MCP servers"] + [_tool_line(t) for t in d.mcp]
    if d.cli:
        out += ["", "### CLI", ", ".join(f"`{t.name}`" for t in d.cli)]
    if d.skills:
        out += ["", "### Skills"]
        for t in d.skills:
            desc = " ".join(t.detail.split())
            out.append(f"- `{t.name}`" + (f": {desc[:140]}{'…' if len(desc) > 140 else ''}"
                                          if desc else ""))

    out += ["", "## Bảo mật",
            "- Token chỉ có trong biến môi trường. Không in ra, không ghi vào file, log, commit, "
            "comment Jira hay câu hỏi gửi giám đốc.",
            "- Không push thẳng vào nhánh chính; mọi thay đổi đi qua review và QC."]
    return "\n".join(out) + "\n"


def write_claude_md(path: Path, body: str) -> Path:
    """Ghi/cập nhật section của office trong CLAUDE.md, giữ nguyên phần còn lại."""
    f = path / "CLAUDE.md"
    old = f.read_text(encoding="utf-8") if f.exists() else ""
    block = f"{CLAUDE_MD_BEGIN}\n{body}{CLAUDE_MD_END}\n"
    if CLAUDE_MD_BEGIN in old and CLAUDE_MD_END in old:
        head, _, rest = old.partition(CLAUDE_MD_BEGIN)
        _, _, tail = rest.partition(CLAUDE_MD_END)
        new = head + block + tail.lstrip("\n")
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
    f.write_text(new, encoding="utf-8")
    return f


# ================================================================= apply
@dataclass
class SetupResult:
    entry: OfficeEntry
    roster: Roster
    files: list[tuple[str, Path]]      # (mô tả, đường dẫn)
    notes: list[str]


def apply_setup(a: OfficeAnswers, d: Discovery, building_path: Path | None = None) -> SetupResult:
    errors = a.validate()
    building = load_building(building_path)
    if key_taken(a.key, a.path, building):
        errors.append(f"Key '{a.key}' đã thuộc một office khác trong tòa nhà")
    if errors:
        raise ValueError("; ".join(errors))
    office_dir = a.path / OFFICE_DIR
    office_dir.mkdir(parents=True, exist_ok=True)
    notes = list(d.notes) + gaps(a, d)

    # token → secrets.toml (600), câu trả lời chỉ giữ tham chiếu
    store = load_secrets()
    before = repr(store)
    for i, r in enumerate(a.repos):
        r.token_ref = store_token(store, a.key, f"repo.{i}", r.token, r.token_ref)
        r.token = ""
    if a.jira:
        a.jira.token_ref = store_token(store, a.key, "jira", a.jira.token, a.jira.token_ref)
        a.jira.token = ""
    if a.cicd:
        a.cicd.token_ref = store_token(store, a.key, "cicd", a.cicd.token, a.cicd.token_ref)
        a.cicd.token = ""
    files: list[tuple[str, Path]] = []
    if repr(store) != before:
        files.append(("Token (quyền 600)", save_secrets(store)))

    config = office_dir / CONFIG_NAME
    config.write_text(dump_config(a, final_allowed_tools(a, d)), encoding="utf-8")
    files.append(("Cấu hình endpoint", config))

    roster = build_workflow(a, d)
    roster_file = a.path / DEFAULT_ROSTER_PATH
    generated = (roster_file.exists() and roster_file.read_text(encoding="utf-8")
                 .startswith(ROSTER_HEADER))
    if roster_file.exists() and not generated and not a.overwrite_roster:
        roster_file = office_dir / ROSTER_GENERATED
        notes.append(f"Giữ nguyên {DEFAULT_ROSTER_PATH}; workflow mới ghi ở {roster_file.name} "
                     "(bật 'ghi đè đội hình' để dùng)")
    roster_file.write_text(dump_roster(roster), encoding="utf-8")
    files.append(("Workflow / đội hình", roster_file))

    body = render_prompt(a, d, roster)
    if a.prompt_target == "claude_md":
        files.append(("Prompt (section trong CLAUDE.md)", write_claude_md(a.path, body)))
        stale = office_dir / PROMPT_NAME
        if stale.exists():
            stale.unlink()  # tránh launch nạp thêm bản cũ
    else:
        prompt = office_dir / PROMPT_NAME
        prompt.write_text(body, encoding="utf-8")
        files.append(("Prompt chung (launch tự nạp)", prompt))

    # đăng ký vào tòa nhà: cùng thư mục thì cập nhật, không thì thêm tầng mới
    entry = OfficeEntry(key=a.key, name=a.name, path=a.path, project=a.project)
    same = [i for i, o in enumerate(building.offices) if o.path == a.path]
    if same:
        old = building.offices[same[0]]
        building.offices[same[0]] = OfficeEntry(a.key, a.name, a.path, a.project, old.events,
                                                old.roster)
        entry = building.offices[same[0]]
    else:
        building.offices.append(entry)
    files.append(("Tòa nhà", save_building(building, building_path or building.source)))
    return SetupResult(entry=entry, roster=roster, files=files, notes=notes)


def key_taken(key: str, path: Path, building: Building) -> bool:
    return any(o.key == key and o.path != Path(path).resolve() for o in building.offices)
