"""Usage Claude theo cửa sổ 5 giờ và giới hạn tuần.

Hai nguồn, cùng ghi một file snapshot; panel trên UI chỉ đọc file đó:

- phiên agent do bộ điều phối chạy (`claude -p --output-format stream-json`): `run-agent` bắt
  sự kiện `rate_limit_event` (`rate_limit_info.unifiedWindows`) → `parse_stream_event` +
  `update` (load → merge → save dưới khóa file);
- phiên interactive: JSON Claude Code đưa vào stdin của lệnh statusLine
  (`rate_limits.five_hour` / `rate_limits.seven_day`, mỗi cái có `used_percentage`, `resets_at`)
  → `agents-office statusline`.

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


# rate_limit_event của `claude -p --output-format stream-json`: loại cửa sổ → trường snapshot
_STREAM_WINDOWS = {"five_hour": "five_hour", "seven_day": "seven_day"}


def _utilization_pct(raw, *, ratio: bool = False) -> float | None:
    """`utilization` ≤ 1 là tỉ lệ (0.42 → 42%), > 1 coi là phần trăm sẵn.

    `ratio=True` (nguồn `unifiedWindows`, lấy từ header anthropic-ratelimit-unified-*-utilization):
    luôn là tỉ lệ, kể cả khi vượt 1 (1.02 → 100%)."""
    if not _is_number(raw) or raw != raw:  # NaN
        return None
    pct = float(raw) * 100 if ratio or raw <= 1 else float(raw)
    return min(100.0, max(0.0, pct))


def _unified_window(raw) -> UsageWindow | None:
    if not isinstance(raw, dict):
        return None
    pct = _utilization_pct(raw.get("utilization"), ratio=True)
    if pct is None:
        return None
    return UsageWindow(used_percentage=pct, resets_at=_parse_reset(raw.get("resetsAt")))


def parse_stream_event(event, now: datetime | None = None) -> UsageSnapshot | None:
    """Snapshot từ sự kiện `rate_limit_event`; None nếu không dùng được. Không raise.

    Định dạng của Claude Code (đối chiếu bản 2.1.333): số liệu nằm trong
    `rate_limit_info.unifiedWindows.{five_hour,seven_day}` = {utilization: tỉ lệ 0..1,
    resetsAt: epoch giây} — một sự kiện đủ cả hai cửa sổ, có cả ở trạng thái "allowed":

        {"type": "rate_limit_event",
         "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour",
                             "resetsAt": 1764590400, "isUsingOverage": false,
                             "unifiedWindows": {
                                 "five_hour": {"utilization": 0.42, "resetsAt": 1764590400},
                                 "seven_day": {"utilization": 0.17, "resetsAt": 1765000000}}}}

    Không có `unifiedWindows` dùng được thì lấy `rateLimitType` + `utilization` ở cấp trên
    (chỉ có khi status=allowed_warning) — một cửa sổ.
    """
    if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
        return None
    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return None
    windows = {"five_hour": None, "seven_day": None}
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for field in _STREAM_WINDOWS:
            windows[_STREAM_WINDOWS[field]] = _unified_window(unified.get(field))
    if windows["five_hour"] is None and windows["seven_day"] is None:
        field = _STREAM_WINDOWS.get(info.get("rateLimitType"))
        pct = _utilization_pct(info.get("utilization"))
        if field is None or pct is None:
            return None
        windows[field] = UsageWindow(used_percentage=pct,
                                     resets_at=_parse_reset(info.get("resetsAt")))
    return UsageSnapshot(**windows, updated_at=now or _now())


def merge(old: UsageSnapshot | None, new: UsageSnapshot) -> UsageSnapshot:
    """Cửa sổ `new` không có thì lấy từ `old`, trừ khi cửa sổ cũ đã qua giờ reset."""
    if old is None:
        return new

    def pick(fresh: UsageWindow | None, prev: UsageWindow | None) -> UsageWindow | None:
        if fresh is not None:
            return fresh
        if prev is None or (prev.resets_at is not None and prev.resets_at <= new.updated_at):
            return None
        return prev

    return UsageSnapshot(five_hour=pick(new.five_hour, old.five_hour),
                         seven_day=pick(new.seven_day, old.seven_day),
                         updated_at=new.updated_at)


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


def update(snap: UsageSnapshot, path: Path | None = None) -> UsageSnapshot:
    """load → merge → save dưới khóa `<file>.lock` (nhiều agent ghi song song không đè nhau).

    Không có fcntl (Windows) thì ghi không khóa. Lỗi IO được raise (OSError)."""
    path = path or usage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover
        fcntl = None
    with open(path.with_name(path.name + ".lock"), "a") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        merged = merge(load(path), snap)
        save(merged, path)
    return merged


def claude_settings_path() -> Path:
    """Settings người dùng của Claude Code (`$CLAUDE_CONFIG_DIR` hoặc ~/.claude)."""
    root = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return Path(root) / "settings.json"


def statusline_command() -> str:
    import shlex
    import sys
    return shlex.join([sys.executable, "-m", "agents_office", "statusline"])


class InstallError(Exception):
    """Không gắn được statusLine (file hỏng, đã có statusLine khác…)."""


def install_statusline(path: Path | None = None, *, force: bool = False) -> str:
    """Gắn `agents-office statusline` vào settings toàn cục của Claude Code; trả thông báo.

    Không ghi đè statusLine khác trừ khi `force`; file JSON hỏng thì không đụng tới.
    Ghi nguyên tử, giữ nguyên các khóa khác."""
    path = path or claude_settings_path()
    command = statusline_command()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as e:
        raise InstallError(f"không đọc được {path}: {e}") from e
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise InstallError(f"{path} không phải JSON hợp lệ ({e}); sửa tay rồi chạy lại") from e
    if not isinstance(data, dict):
        raise InstallError(f"{path} không phải object JSON; sửa tay rồi chạy lại")
    current = data.get("statusLine")
    if isinstance(current, dict) and current.get("command") == command:
        return f"statusLine đã được gắn sẵn trong {path}"
    if current is not None and not force:
        raise InstallError(
            f"{path} đã có statusLine khác: {json.dumps(current, ensure_ascii=False)}\n"
            f"Dùng --force để thay bằng agents-office, hoặc tự gọi lệnh sau trong statusLine "
            f"của bạn (nó đọc JSON từ stdin):\n  {command}")
    data["statusLine"] = {"type": "command", "command": command}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return f"đã gắn statusLine vào {path} (có hiệu lực ở phiên Claude Code interactive mới)"


def describe(snap: UsageSnapshot | None, path: Path | None = None) -> str:
    """Mô tả snapshot hiện tại cho `agents-office usage`."""
    path = path or usage_path()
    if snap is None:
        return (f"Chưa có dữ liệu usage ({path}).\n"
                "Nguồn: phiên agent do bộ điều phối chạy, hoặc phiên interactive có statusLine "
                "(agents-office usage --install-statusline).")
    lines = [f"File: {path}",
             f"Cập nhật: {snap.updated_at.astimezone():%Y-%m-%d %H:%M}"
             f"{' (cũ)' if snap.is_stale() else ''}"]
    for label, w in (("5h", snap.five_hour), ("Tuần", snap.seven_day)):
        if w is None:
            lines.append(f"{label:<5} —")
            continue
        reset = f", reset {w.resets_at.astimezone():%Y-%m-%d %H:%M}" if w.resets_at else ""
        lines.append(f"{label:<5} {w.used_percentage:.0f}%{reset}")
    return "\n".join(lines)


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
