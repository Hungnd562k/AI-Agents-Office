"""Roles, nhân sự và pipeline.

Mặc định lấy từ workflow CD_NOVA_AI (AGENTS.md). Đội hình khác khai báo bằng TOML
(`.office/roster.toml`, `--roster` hoặc $AGENTS_OFFICE_ROSTER), xem `Roster`/`load_roster`.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from agents_office.models import Agent, Role, Stage

ROLES: dict[str, Role] = {
    r.key: r
    for r in (
        Role("lead", "LEAD", "Điều phối / Tech Lead", "#d75fd7",
             ("Đọc Jira, spec, acceptance criteria", "Chốt API contract BE/FE",
              "Giao việc cho subagent", "Tích hợp, ghi candidate SHA")),
        Role("analyst", "ANALYST", "Phân tích & tái hiện", "#da70d6",
             ("Tái hiện lỗi", "Xác định nguyên nhân & phạm vi BE/FE", "Ghi base SHA")),
        Role("indexer", "INDEX", "Thủ thư code (GitNexus/CodeGraph)", "#00d7d7",
             ("Tra cứu symbol, call path", "Kiểm tra freshness index", "Index worktree ticket")),
        Role("dba", "DBA", "Dữ liệu (read-only)", "#d7af00",
             ("Đối chiếu schema/routine", "SELECT read-only, có timeout",
              "Soạn migration khi được phép")),
        Role("be", "BE", "Backend (.NET cd-host-suite)", "#3a96ff",
             ("Sửa API trong worktree riêng", "Viết test", "Trả commit SHA + kết quả test")),
        Role("fe", "FE", "Frontend (Blazor cd-boclient-web)", "#00d787",
             ("Sửa màn hình trong worktree riêng", "Bám API contract", "Trả commit SHA")),
        Role("qc", "QC", "Kiểm thử độc lập", "#ffaf00",
             ("Lập test trước khi xem diff", "Test đúng candidate SHA",
              "Trả PASS / FAIL / BLOCKED kèm evidence")),
        Role("release", "RELEASE", "Phát hành", "#ff5f5f",
             ("Tạo branch/MR vào dev", "Diff dev → test", "Merge test, theo dõi CI/CD")),
        Role("reporter", "JIRA", "Báo cáo Jira & evidence", "#8787ff",
             ("Comment Nguyên nhân / Cách sửa / Kết quả", "Đính ảnh evidence",
              "Chuyển trạng thái ticket")),
        Role("janitor", "CLEAN", "Dọn worktree & branch", "#a8a8a8",
             ("git worktree remove", "Xóa branch local đã merge", "Báo tài nguyên còn giữ")),
    )
}

ROOMS: list[str] = [
    "Phòng Điều phối",
    "Thư viện & Dữ liệu",
    "Khu Dev",
    "Lab QC",
    "Release & Ops",
]

_PEOPLE = [
    ("An", "lead", "Phòng Điều phối"),
    ("Bình", "analyst", "Phòng Điều phối"),
    ("Châu", "analyst", "Phòng Điều phối"),
    ("Vy", "indexer", "Thư viện & Dữ liệu"),
    ("Dũng", "dba", "Thư viện & Dữ liệu"),
    ("Hải", "be", "Khu Dev"),
    ("Khoa", "be", "Khu Dev"),
    ("Lan", "fe", "Khu Dev"),
    ("Mai", "fe", "Khu Dev"),
    ("Ngọc", "qc", "Lab QC"),
    ("Phúc", "qc", "Lab QC"),
    ("Quân", "release", "Release & Ops"),
    ("Trang", "reporter", "Release & Ops"),
    ("Sơn", "janitor", "Release & Ops"),
]


def build_roster() -> list[Agent]:
    return [
        Agent(id=f"a{i}", name=name, role=ROLES[role], room=room)
        for i, (name, role, room) in enumerate(_PEOPLE)
    ]


STAGES: list[Stage] = [
    Stage("intake", "Tiếp nhận", ("lead",)),
    Stage("analyze", "Phân tích", ("analyst", "indexer", "dba")),
    Stage("build", "Build", ("@scope",)),
    Stage("integrate", "Tích hợp", ("lead",)),
    Stage("qc", "QC", ("qc",)),
    Stage("release", "Release", ("release",)),
    Stage("report", "Jira", ("reporter",)),
    Stage("cleanup", "Dọn dẹp", ("janitor",)),
]

# Mô tả việc theo (stage, role)
TASKS: dict[tuple[str, str], str] = {
    ("intake", "lead"): "Đọc Jira + acceptance criteria",
    ("analyze", "analyst"): "Tái hiện lỗi, tìm nguyên nhân",
    ("analyze", "indexer"): "Tra call path bằng GitNexus",
    ("analyze", "dba"): "Đối chiếu schema read-only",
    ("build", "be"): "Sửa API trong worktree BE",
    ("build", "fe"): "Sửa màn hình Blazor",
    ("integrate", "lead"): "Tích hợp, ghi candidate SHA",
    ("qc", "qc"): "Test candidate SHA",
    ("release", "release"): "MR → dev → test, chờ CI",
    ("report", "reporter"): "Viết comment + evidence",
    ("cleanup", "janitor"): "Dọn worktree/branch",
}

SAMPLE_TICKETS: list[tuple[str, str]] = [
    ("Lỗi tính phí khi đổi kỳ hạn", ("be",)),
    ("Màn hình tra cứu không phân trang", ("fe",)),
    ("Thêm trường ghi chú vào hồ sơ", ("be", "fe")),
    ("API báo cáo trả 500 khi rỗng", ("be",)),
    ("Sai định dạng ngày trên form duyệt", ("fe",)),
    ("Đồng bộ trạng thái hợp đồng", ("be", "fe")),
    ("Timeout khi xuất Excel", ("be",)),
    ("Nút Lưu bị disable sai điều kiện", ("fe",)),
]


# ---------------------------------------------------------------- Roster
ENV_ROSTER = "AGENTS_OFFICE_ROSTER"
DEFAULT_ROSTER_PATH = Path(".office/roster.toml")


@dataclass(frozen=True)
class Roster:
    """Đội hình + pipeline. Mặc định là CD_NOVA_AI; có thể đọc từ file TOML."""

    roles: dict[str, Role]
    people: tuple[tuple[str, str, str, str], ...]  # (id, tên, role key, phòng)
    stages: tuple[Stage, ...]
    tasks: dict[tuple[str, str], str] = field(default_factory=dict)
    name: str = "CD_NOVA_AI"
    source: Path | None = None  # file đã đọc; None = mặc định trong code

    @property
    def rooms(self) -> list[str]:
        return list(dict.fromkeys(room for *_, room in self.people))

    def build_agents(self) -> list[Agent]:
        return [Agent(id=pid, name=name, role=self.roles[role], room=room)
                for pid, name, role, room in self.people]

    def stage_index(self, key: str) -> int | None:
        return next((i for i, s in enumerate(self.stages) if s.key == key), None)

    def stage_for_role(self, role: str) -> int:
        """Stage đầu tiên có role này (cho ticket theo phiên); không có thì stage 0."""
        return next((i for i, s in enumerate(self.stages) if role in s.roles), 0)

    def task_for(self, stage: Stage, role: str) -> str:
        return self.tasks.get((stage.key, role), stage.label)


DEFAULT_ROSTER = Roster(
    roles=ROLES,
    people=tuple((f"a{i}", name, role, room) for i, (name, role, room) in enumerate(_PEOPLE)),
    stages=tuple(STAGES),
    tasks=TASKS,
)


class RosterError(ValueError):
    pass


def load_roster(path: Path | str) -> Roster:
    """Đọc đội hình từ TOML. Định dạng: xem `agents-office roster init`."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise RosterError(f"{path}: {e}") from e

    def need(obj: dict, key: str, where: str):
        if key not in obj or obj[key] in ("", None):
            raise RosterError(f"{path}: {where} thiếu '{key}'")
        return obj[key]

    roles: dict[str, Role] = {}
    for i, r in enumerate(data.get("roles", [])):
        where = f"roles[{i}]"
        key = str(need(r, "key", where))
        if key in roles:
            raise RosterError(f"{path}: role '{key}' bị trùng")
        roles[key] = Role(key, str(r.get("label") or key.upper()), str(need(r, "title", where)),
                          str(r.get("color") or "#8a8a8a"),
                          tuple(str(d) for d in r.get("duties", [])))
    if not roles:
        raise RosterError(f"{path}: cần ít nhất một [[roles]]")

    people: list[tuple[str, str, str, str]] = []
    for i, p in enumerate(data.get("people", [])):
        where = f"people[{i}]"
        pid = str(p.get("id") or f"a{i}")
        role = str(need(p, "role", where))
        if role not in roles:
            raise RosterError(f"{path}: {where} có role '{role}' không khai báo")
        if any(pid == x[0] for x in people):
            raise RosterError(f"{path}: id nhân viên '{pid}' bị trùng")
        people.append((pid, str(need(p, "name", where)), role,
                       str(p.get("room") or roles[role].title)))
    if not people:
        raise RosterError(f"{path}: cần ít nhất một [[people]]")

    stages: list[Stage] = []
    for i, s in enumerate(data.get("stages", [])):
        where = f"stages[{i}]"
        key = str(need(s, "key", where))
        if any(key == x.key for x in stages):
            raise RosterError(f"{path}: stage '{key}' bị trùng")
        stage_roles = tuple(str(r) for r in s.get("roles", []))
        unknown = [r for r in stage_roles if r not in roles and r != "@scope"]
        if unknown:
            raise RosterError(f"{path}: {where} có role không khai báo: {', '.join(unknown)}")
        stages.append(Stage(key, str(s.get("label") or key), stage_roles))
    if not stages:
        raise RosterError(f"{path}: cần ít nhất một [[stages]]")

    tasks: dict[tuple[str, str], str] = {}
    for stage_key, by_role in (data.get("tasks") or {}).items():
        for role, text in by_role.items():
            tasks[(stage_key, role)] = str(text)

    return Roster(roles=roles, people=tuple(people), stages=tuple(stages), tasks=tasks,
                  name=str(data.get("name") or path.stem), source=path.resolve())


def resolve_roster(path: Path | str | None = None) -> Roster:
    """--roster > $AGENTS_OFFICE_ROSTER > .office/roster.toml (nếu có) > mặc định."""
    if path:
        return load_roster(path)
    if os.environ.get(ENV_ROSTER):
        return load_roster(os.environ[ENV_ROSTER])
    if DEFAULT_ROSTER_PATH.exists():
        return load_roster(DEFAULT_ROSTER_PATH)
    return DEFAULT_ROSTER


def roster_template() -> str:
    return (resources.files("agents_office") / "roster_template.toml").read_text(encoding="utf-8")
