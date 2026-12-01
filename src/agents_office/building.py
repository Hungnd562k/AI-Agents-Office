"""Tòa nhà: danh sách các office, mỗi office là một bộ service với workflow riêng.

File cấu hình (mặc định `~/.config/agents-office/building.toml`, hoặc `$AGENTS_OFFICE_BUILDING`):

    name = "Tòa nhà AI"

    [[offices]]
    key = "nova"                      # định danh ngắn, duy nhất
    name = "CD_NOVA_AI"               # tên phòng hiện trên tầng
    project = "Tiền gửi có kỳ hạn: API .NET + web Angular"   # phòng này làm project gì
    path = "~/work/cd-host-suite"     # thư mục gốc của bộ service
    # events = "…/events.jsonl"       # mặc định <path>/.office/events.jsonl
    # roster = "…/roster.toml"        # mặc định <path>/.office/roster.toml nếu có

Mỗi office giữ event log và đội hình riêng, không dùng chung gì với office khác. Tòa nhà chỉ
đọc các log đó để hiện tổng quan và gom câu hỏi về một chỗ.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from agents_office.events import DEFAULT_PATH as EVENTS_REL, EventLogOffice
from agents_office.roster import DEFAULT_ROSTER, DEFAULT_ROSTER_PATH, Roster, load_roster

ENV_BUILDING = "AGENTS_OFFICE_BUILDING"
DEFAULT_NAME = "Tòa nhà AI Agents"


class BuildingError(ValueError):
    pass


def default_building_path() -> Path:
    if os.environ.get(ENV_BUILDING):
        return Path(os.environ[ENV_BUILDING])
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "agents-office" / "building.toml"


@dataclass(frozen=True)
class OfficeEntry:
    key: str
    name: str
    path: Path
    project: str = ""
    events: Path | None = None
    roster: Path | None = None

    @property
    def events_path(self) -> Path:
        return self.events or self.path / EVENTS_REL

    @property
    def roster_path(self) -> Path | None:
        if self.roster:
            return self.roster
        candidate = self.path / DEFAULT_ROSTER_PATH
        return candidate if candidate.exists() else None

    def load_roster(self) -> Roster:
        """Đội hình riêng của office; không đọc biến môi trường hay thư mục hiện tại."""
        path = self.roster_path
        return load_roster(path) if path else DEFAULT_ROSTER

    def open(self) -> EventLogOffice:
        if not self.path.is_dir():
            raise BuildingError(f"không thấy thư mục {self.path}")
        return EventLogOffice(self.events_path, roster=self.load_roster())


@dataclass
class Building:
    name: str = DEFAULT_NAME
    offices: list[OfficeEntry] = field(default_factory=list)
    source: Path | None = None

    def get(self, key: str) -> OfficeEntry:
        for o in self.offices:
            if o.key == key:
                return o
        raise BuildingError(f"không có office '{key}' "
                            f"(đang có: {', '.join(o.key for o in self.offices) or 'trống'})")


def _path(raw: str, base: Path) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def load_building(path: Path | str | None = None) -> Building:
    """Đọc file tòa nhà. File chưa tồn tại → tòa nhà trống."""
    path = Path(path) if path else default_building_path()
    if not path.exists():
        return Building(source=path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise BuildingError(f"{path}: {e}") from e
    base = path.parent
    offices: list[OfficeEntry] = []
    for i, raw in enumerate(data.get("offices", [])):
        where = f"{path}: [[offices]] thứ {i + 1}"
        for need in ("key", "path"):
            if not raw.get(need):
                raise BuildingError(f"{where} thiếu '{need}'")
        if any(o.key == raw["key"] for o in offices):
            raise BuildingError(f"{where}: key '{raw['key']}' bị trùng")
        offices.append(OfficeEntry(
            key=str(raw["key"]), name=str(raw.get("name") or raw["key"]),
            path=_path(raw["path"], base), project=str(raw.get("project", "")),
            events=_path(raw["events"], base) if raw.get("events") else None,
            roster=_path(raw["roster"], base) if raw.get("roster") else None))
    return Building(name=str(data.get("name") or DEFAULT_NAME), offices=offices, source=path)


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # chuỗi JSON cũng là basic string hợp lệ của TOML


def dump_building(b: Building) -> str:
    lines = [f"name = {_toml_str(b.name)}"]
    for o in b.offices:
        lines += ["", "[[offices]]", f"key = {_toml_str(o.key)}", f"name = {_toml_str(o.name)}",
                  f"project = {_toml_str(o.project)}", f"path = {_toml_str(str(o.path))}"]
        if o.events:
            lines.append(f"events = {_toml_str(str(o.events))}")
        if o.roster:
            lines.append(f"roster = {_toml_str(str(o.roster))}")
    return "\n".join(lines) + "\n"


def save_building(b: Building, path: Path | str | None = None) -> Path:
    target = Path(path or b.source or default_building_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_building(b), encoding="utf-8")
    return target


def slug(text: str) -> str:
    """"Văn phòng Đầu tư" → "van-phong-dau-tu"."""
    text = unicodedata.normalize("NFKD", text.lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "office"
