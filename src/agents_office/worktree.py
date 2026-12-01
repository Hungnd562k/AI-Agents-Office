"""Worktree riêng cho từng ticket: các ticket chạy song song không sửa đè code của nhau.

- Thư mục office là một repo git → một worktree, nhánh `<prefix><ticket>`.
- Thư mục office chứa nhiều repo con (workspace) → mỗi repo con một worktree, đặt cạnh
  nhau trong cùng thư mục ticket, giữ nguyên tên; file hướng dẫn ở gốc (CLAUDE.md,
  AGENTS.md) được link sang.
- Không có git → dùng chung thư mục office (không cô lập được).

Worktree nằm ngoài repo (`~/.local/share/agents-office/worktrees/<office>/<ticket>`), không
lẫn vào `git status` của project. Ticket xong vẫn giữ worktree và nhánh để còn tạo MR.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT_DOCS = ("CLAUDE.md", "AGENTS.md", "CLAUDE.local.md")


class WorktreeError(RuntimeError):
    pass


def worktrees_root() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "agents-office" / "worktrees"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          timeout=120)


def is_repo_root(path: Path) -> bool:
    r = _git(path, "rev-parse", "--show-toplevel")
    return r.returncode == 0 and Path(r.stdout.strip()).resolve() == path.resolve()


def sub_repos(path: Path) -> list[Path]:
    return sorted(p for p in path.iterdir()
                  if p.is_dir() and not p.name.startswith(".") and (p / ".git").exists())


def _base(repo: Path, main_branch: str) -> str:
    for ref in (main_branch, f"origin/{main_branch}"):
        if main_branch and _git(repo, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
            return ref
    return "HEAD"


def add_worktree(repo: Path, target: Path, branch: str, main_branch: str = "") -> Path:
    """Tạo (hoặc dùng lại) worktree `target` của `repo` trên nhánh `branch`."""
    if (target / ".git").exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    exists = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0
    args = (["worktree", "add", str(target), branch] if exists
            else ["worktree", "add", "-b", branch, str(target), _base(repo, main_branch)])
    r = _git(repo, *args)
    if r.returncode != 0:
        raise WorktreeError(f"git worktree add ({repo.name}): {r.stderr.strip() or r.stdout.strip()}")
    return target


def prepare(office_path: Path, office_key: str, ticket: str, *, branch_prefix: str = "agent/",
            main_branch: str = "", root: Path | None = None) -> tuple[Path, str]:
    """Thư mục làm việc cho ticket. Trả (cwd, ghi chú); không có git thì cwd là office_path."""
    office_path = office_path.resolve()
    target = (root or worktrees_root()) / office_key / ticket
    branch = f"{branch_prefix}{ticket}"
    if is_repo_root(office_path):
        return add_worktree(office_path, target, branch, main_branch), f"worktree nhánh {branch}"
    repos = sub_repos(office_path)
    if not repos:
        return office_path, "không có git: dùng chung thư mục office"
    target.mkdir(parents=True, exist_ok=True)
    for repo in repos:
        add_worktree(repo, target / repo.name, branch, main_branch)
    for name in ROOT_DOCS:
        src, dst = office_path / name, target / name
        if src.is_file() and not dst.exists():
            dst.symlink_to(src)
    return target, f"{len(repos)} worktree nhánh {branch}"
