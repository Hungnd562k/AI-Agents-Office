"""Roles, nhân sự và pipeline — lấy từ workflow CD_NOVA_AI (AGENTS.md)."""

from __future__ import annotations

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
