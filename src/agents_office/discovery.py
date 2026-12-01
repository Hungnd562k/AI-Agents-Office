"""Dò công cụ có sẵn trên máy: CLI trên PATH, MCP server của Claude Code, skill.

Chỉ đọc tên, loại kết nối, trạng thái và mô tả. Không bao giờ lấy `env`, header hay đối số
dòng lệnh của MCP server, vì đó là chỗ người ta hay đặt token.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# Nhóm năng lực, nhận diện bằng từ khóa trong tên (công cụ, MCP server, skill).
CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "issue": ("Quản lý ticket", ("jira", "atlassian", "acli", "linear", "youtrack")),
    "github": ("GitHub", ("github", "gh")),
    "gitlab": ("GitLab", ("gitlab", "glab")),
    "code_index": ("Chỉ mục code", ("codegraph", "gitnexus", "sourcegraph", "lsp")),
    "docs": ("Tài liệu", ("rag", "docs", "confluence", "notion", "drive", "text-to-md")),
    "db": ("Database", ("db", "sql", "postgres", "psql", "mysql", "mongo", "redis", "sqlcmd")),
    "browser": ("Trình duyệt", ("chrome", "browser", "playwright", "puppeteer", "selenium")),
    "ci": ("CI/CD", ("jenkins", "actions", "pipeline", "argocd", "az", "azure")),
    "container": ("Container", ("docker", "podman", "kubectl", "helm", "k8s")),
    "debug": ("Debug", ("debug", "trace", "sentry", "grafana", "kibana")),
    "review": ("Review", ("review", "impact", "refactor")),
}

# CLI đáng quan tâm: tên → mô tả ngắn.
CLI_TOOLS: dict[str, str] = {
    "git": "Git", "gh": "GitHub CLI", "glab": "GitLab CLI", "jira": "Jira CLI",
    "acli": "Atlassian CLI", "az": "Azure CLI", "jenkins-cli": "Jenkins CLI",
    "docker": "Docker", "podman": "Podman", "kubectl": "Kubernetes", "helm": "Helm",
    "dotnet": ".NET SDK", "node": "Node.js", "npm": "npm", "pnpm": "pnpm", "yarn": "Yarn",
    "ng": "Angular CLI", "python3": "Python", "uv": "uv", "java": "Java", "mvn": "Maven",
    "gradle": "Gradle", "go": "Go", "cargo": "Rust/Cargo",
    "psql": "PostgreSQL client", "mysql": "MySQL client", "sqlcmd": "SQL Server client",
    "redis-cli": "Redis client", "mongosh": "MongoDB shell",
    "codegraph": "CodeGraph", "gitnexus": "GitNexus", "rg": "ripgrep", "jq": "jq",
    "curl": "curl", "claude": "Claude Code",
}

Runner = Callable[..., subprocess.CompletedProcess]


def categorize(name: str, extra: str = "") -> tuple[str, ...]:
    words = set(re.split(r"[^a-z0-9]+", f"{name} {extra}".lower()))
    text = f"{name} {extra}".lower()
    found = []
    for key, (_, keys) in CATEGORIES.items():
        # từ khóa ngắn (gh, az, db) phải khớp nguyên từ, từ khóa dài thì khớp chuỗi con
        if any((k in words) if len(k) <= 3 else (k in text) for k in keys):
            found.append(key)
    return tuple(found)


@dataclass(frozen=True)
class Tool:
    kind: str            # "cli" | "mcp" | "skill"
    name: str
    detail: str = ""     # mô tả / loại kết nối
    status: str = ""     # MCP: connected | failed | needs-auth | configured
    scope: str = ""      # MCP: claude.ai | user | project ; skill: user | project
    categories: tuple[str, ...] = ()


@dataclass
class Discovery:
    cli: list[Tool] = field(default_factory=list)
    mcp: list[Tool] = field(default_factory=list)
    skills: list[Tool] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def all(self) -> list[Tool]:
        return [*self.mcp, *self.cli, *self.skills]

    def by_category(self, category: str) -> list[Tool]:
        return [t for t in self.all if category in t.categories]

    def has(self, category: str) -> bool:
        return bool(self.by_category(category))

    def cli_names(self) -> set[str]:
        return {t.name for t in self.cli}


# ------------------------------------------------------------------- CLI
def discover_cli(which: Callable[[str], str | None] = shutil.which) -> list[Tool]:
    return [Tool("cli", name, desc, categories=categorize(name, desc))
            for name, desc in sorted(CLI_TOOLS.items()) if which(name)]


# ------------------------------------------------------------------- MCP
_MCP_LINE = re.compile(r"^(?P<name>.+?): (?P<target>.+) - (?P<status>.+)$")


def parse_mcp_list(output: str) -> list[Tool]:
    """Dòng `claude mcp list`: `name: target - ✔ Connected`. Bỏ target (có thể chứa token)."""
    tools = []
    for line in output.splitlines():
        m = _MCP_LINE.match(line.strip())
        if not m:
            continue
        name, target, raw = m["name"].strip(), m["target"].strip(), m["status"].lower()
        status = ("connected" if "connected" in raw else
                  "needs-auth" if "auth" in raw else "failed" if "fail" in raw else raw.strip())
        transport = "http" if target.startswith(("http://", "https://")) else "stdio"
        scope = "claude.ai" if name.startswith("claude.ai ") else ""
        tools.append(Tool("mcp", name, transport, status, scope, categorize(name)))
    return tools


def _mcp_from_files(cwd: Path, home: Path) -> list[Tool]:
    """MCP khai báo trong ~/.claude.json (user + project) và <cwd>/.mcp.json."""
    found: dict[str, Tool] = {}

    def add(servers: dict, scope: str) -> None:
        for name, cfg in (servers or {}).items():
            cfg = cfg if isinstance(cfg, dict) else {}
            transport = cfg.get("type") or ("http" if cfg.get("url") else "stdio")
            found[name] = Tool("mcp", name, transport, "configured", scope, categorize(name))

    try:
        data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    add(data.get("mcpServers"), "user")
    add((data.get("projects") or {}).get(str(cwd), {}).get("mcpServers"), "project")
    try:
        add(json.loads((cwd / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers"),
            "project")
    except (OSError, ValueError):
        pass
    return list(found.values())


def discover_mcp(cwd: Path, home: Path, use_claude: bool = True,
                 runner: Runner = subprocess.run, notes: list[str] | None = None) -> list[Tool]:
    from_files = _mcp_from_files(cwd, home)
    listed: list[Tool] = []
    if use_claude and (runner is not subprocess.run or shutil.which("claude")):
        try:
            out = runner(["claude", "mcp", "list"], cwd=cwd, capture_output=True, text=True,
                         timeout=60)
            listed = parse_mcp_list(out.stdout)
        except (OSError, subprocess.TimeoutExpired) as e:
            if notes is not None:
                notes.append(f"không chạy được `claude mcp list`: {e}")
    scopes = {t.name: t.scope for t in from_files}
    merged = {t.name: Tool("mcp", t.name, t.detail, t.status, t.scope or scopes.get(t.name, ""),
                           t.categories) for t in listed}
    for t in from_files:
        merged.setdefault(t.name, t)
    return sorted(merged.values(), key=lambda t: t.name.lower())


# ----------------------------------------------------------------- skill
def _frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---"):
        return {}
    head = text.split("---", 2)[1] if text.count("---") >= 2 else ""
    out = {}
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("name", "description"):
            out[key.strip()] = value.strip().strip('"')
    return out


def discover_skills(cwd: Path, home: Path) -> list[Tool]:
    found: dict[str, Tool] = {}
    for scope, root in (("user", home / ".claude" / "skills"),
                        ("project", cwd / ".claude" / "skills")):
        for skill_md in sorted(root.glob("*/SKILL.md")) if root.is_dir() else ():
            try:
                meta = _frontmatter(skill_md.read_text(encoding="utf-8"))
            except OSError:
                continue
            name = meta.get("name") or skill_md.parent.name
            desc = meta.get("description", "")
            found[name] = Tool("skill", name, desc, scope=scope, categories=categorize(name))
    return sorted(found.values(), key=lambda t: t.name)


def discover(cwd: Path, *, use_claude: bool = True, home: Path | None = None,
             which: Callable[[str], str | None] = shutil.which,
             runner: Runner = subprocess.run) -> Discovery:
    home = home or Path.home()
    d = Discovery()
    d.cli = discover_cli(which)
    d.mcp = discover_mcp(cwd, home, use_claude=use_claude, runner=runner, notes=d.notes)
    d.skills = discover_skills(cwd, home)
    return d
