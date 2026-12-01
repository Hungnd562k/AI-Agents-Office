"""Usage Claude theo cửa sổ 5 giờ và giới hạn tuần.

Nguồn duy nhất là JSON mà Claude Code đưa vào stdin của lệnh statusLine
(`rate_limits.five_hour` / `rate_limits.seven_day`, mỗi cái có `used_percentage`, `resets_at`).
`agents-office statusline` ghi snapshot ra file; panel trên UI chỉ đọc file đó.
Không đọc credential, không gọi API nào.

Định dạng file (cửa sổ thiếu thì là null):

    {"updated_at": "2026-12-01T07:30:00+00:00",
     "five_hour": {"used_percentage": 42.0, "resets_at": 1764577800},
     "seven_day": {"used_percentage": 18.0, "resets_at": 1765000000}}
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ENV_USAGE = "AGENTS_OFFICE_USAGE"
STALE_AFTER = timedelta(minutes=15)
_MS_THRESHOLD = 1e12  # epoch lớn hơn mức này thì là mili giây


def usage_path() -> Path:
    if os.environ.get(ENV_USAGE):
        return Path(os.environ[ENV_USAGE])
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "agents-office" / "usage.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class UsageWindow:
    used_percentage: float  # 0..100
    resets_at: datetime | None  # tz-aware UTC


@dataclass(frozen=True)
class UsageSnapshot:
    five_hour: UsageWindow | None
    seven_day: UsageWindow | None
    updated_at: datetime  # tz-aware UTC

    def is_stale(self, now: datetime | None = None) -> bool:
        return (now or _now()) - self.updated_at > STALE_AFTER


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _parse_reset(raw) -> datetime | None:
    try:
        if _is_number(raw):
            seconds = raw / 1000 if raw > _MS_THRESHOLD else raw
            return datetime.fromtimestamp(seconds, timezone.utc)
        if isinstance(raw, str) and raw:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _parse_window(raw) -> UsageWindow | None:
    if not isinstance(raw, dict):
        return None
    pct = raw.get("used_percentage")
    if not _is_number(pct) or pct != pct:  # NaN
        return None
    return UsageWindow(used_percentage=min(100.0, max(0.0, float(pct))),
                       resets_at=_parse_reset(raw.get("resets_at")))


def parse_statusline(payload, now: datetime | None = None) -> UsageSnapshot | None:
    """Snapshot từ JSON stdin của statusLine; None nếu không có dữ liệu usage. Không raise."""
    if not isinstance(payload, dict):
        return None
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    five, week = _parse_window(limits.get("five_hour")), _parse_window(limits.get("seven_day"))
    if five is None and week is None:
        return None
    return UsageSnapshot(five_hour=five, seven_day=week, updated_at=now or _now())


def _window_json(w: UsageWindow | None):
    if w is None:
        return None
    return {"used_percentage": w.used_percentage,
            "resets_at": int(w.resets_at.timestamp()) if w.resets_at else None}


def save(snapshot: UsageSnapshot, path: Path | None = None) -> None:
    """Ghi nguyên tử: file tạm cùng thư mục rồi os.replace."""
    path = path or usage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"updated_at": snapshot.updated_at.isoformat(),
            "five_hour": _window_json(snapshot.five_hour),
            "seven_day": _window_json(snapshot.seven_day)}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: Path | None = None) -> UsageSnapshot | None:
    """Thiếu file / JSON hỏng / sai schema → None."""
    path = path or usage_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("updated_at"), str):
            return None
        updated = datetime.fromisoformat(data["updated_at"])
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        five, week = _parse_window(data.get("five_hour")), _parse_window(data.get("seven_day"))
    except (OSError, ValueError, TypeError):
        return None
    if five is None and week is None:
        return None
    return UsageSnapshot(five_hour=five, seven_day=week,
                         updated_at=updated.astimezone(timezone.utc))


def statusline_text(payload, snap: UsageSnapshot | None) -> str:
    """Một dòng ngắn cho statusLine, vd "dev1 · DIR-x · 5h 42% · tuần 18%"."""
    from agents_office.hooks import ENV_AGENT, ENV_TICKET
    parts = [v for v in (os.environ.get(ENV_AGENT), os.environ.get(ENV_TICKET)) if v]
    if snap is not None:
        if snap.five_hour is not None:
            parts.append(f"5h {snap.five_hour.used_percentage:.0f}%")
        if snap.seven_day is not None:
            parts.append(f"tuần {snap.seven_day.used_percentage:.0f}%")
    return " · ".join(parts) or "agents-office"
