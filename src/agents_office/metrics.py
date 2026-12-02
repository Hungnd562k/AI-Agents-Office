"""Số liệu hiệu quả của từng phiên làm việc, gom theo office và toàn tòa nhà.

Nguồn dữ liệu:
- Event `session` (hook SessionStart/SessionEnd ghi): nối session id của Claude Code với
  agent, ticket, stage và đường dẫn transcript.
- Lượt chạy của bộ điều phối (`.office/runs/<ticket>/*.json`) chưa có event `session` (chạy
  trước khi có tính năng này) được dò transcript theo thư mục làm việc và giờ bắt đầu.
- Transcript của Claude Code (`~/.claude/projects/<cwd>/<session>.jsonl`): usage của từng lần
  gọi API, tool đã gọi, lỗi tool; bản ghi `cost-state` cuối phiên có chi phí USD, thời gian
  gọi API và số dòng code thêm/xóa do chính Claude Code tính.
- Event log của office: kết quả ticket (xong, QC đạt lần đầu, bị trả lại, câu hỏi).

Chỉ đọc, không ghi gì. Transcript đã bị xóa thì phiên đó không có số liệu token/chi phí.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from agents_office.building import Building, OfficeEntry

GROUPS = ("office", "agent", "stage", "ticket", "day", "session")
RUN_MATCH_BEFORE = timedelta(seconds=30)   # transcript có thể bắt đầu sớm hơn giờ ghi run
RUN_MATCH_AFTER = timedelta(minutes=5)
# câu báo của Claude Code khi tool bị chặn quyền (khác lỗi thật của lệnh)
DENIED = ("requires approval", "require approval", "needs approval", "can't be checked before",
          "was blocked", "permission", "denied", "doesn't want to proceed", "was rejected")


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def project_slug(cwd: str | Path) -> str:
    """Tên thư mục transcript của Claude Code cho một cwd ("/a/.b" → "-a--b")."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def _ts(raw: Any) -> datetime | None:
    """ISO (có thể có Z/múi giờ) → datetime local không múi giờ, so được với ts của event."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


# ------------------------------------------------------------- một phiên
@dataclass
class SessionMetrics:
    started: datetime | None = None
    ended: datetime | None = None
    api_calls: int = 0
    prompts: int = 0             # lượt người/bộ điều phối giao việc
    tool_calls: int = 0
    tool_errors: int = 0
    denied: int = 0              # tool bị từ chối quyền
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    startup_context: int = 0     # context của lần gọi API đầu: phần khởi đầu của phiên
    peak_context: int = 0
    cost_usd: float | None = None  # None: transcript chưa có cost-state (phiên dở/bị kill)
    api_ms: int = 0
    tool_ms: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    models: Counter = field(default_factory=Counter)
    denied_cmds: Counter = field(default_factory=Counter)  # lệnh/tool bị chặn → số lần

    @property
    def wall_s(self) -> float:
        return (self.ended - self.started).total_seconds() if self.started and self.ended else 0.0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read + self.cache_write


def _content(entry: dict) -> list:
    c = (entry.get("message") or {}).get("content")
    return c if isinstance(c, list) else []


def _read_jsonl(path: Path) -> Iterable[dict]:
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                yield e


def parse_transcript(path: Path) -> SessionMetrics | None:
    """Số liệu của một transcript; None nếu file không còn. Gộp cả transcript subagent."""
    if not path.is_file():
        return None
    m = SessionMetrics()
    files = [path, *sorted((path.with_suffix("") / "subagents").glob("*.jsonl"))]
    for i, f in enumerate(files):
        _scan(f, m, main=(i == 0))
    return m


def denied_key(name: str, inp: Any) -> str:
    """Tên ngắn của lần gọi bị chặn: lệnh đầu của Bash ("X=1 python3 -" → "python3"), hoặc tên tool."""
    if name != "Bash" or not isinstance(inp, dict):
        return name or "?"
    for word in str(inp.get("command", "")).split():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", word):  # bỏ gán biến môi trường
            return f"Bash({word[:24]})"
    return "Bash"


def _scan(path: Path, m: SessionMetrics, *, main: bool) -> None:
    seen_msg: set[str] = set()
    seen_tool: set[str] = set()
    uses: dict[str, tuple[str, Any]] = {}
    cost_state: dict | None = None
    for e in _read_jsonl(path):
        kind = e.get("type")
        ts = _ts(e.get("timestamp"))
        if ts and main and kind in ("user", "assistant", "system"):
            m.started = min(m.started, ts) if m.started else ts
            m.ended = max(m.ended, ts) if m.ended else ts
        if kind == "assistant":
            msg = e.get("message") or {}
            for b in _content(e):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tid = str(b.get("id") or len(seen_tool))
                    uses[tid] = (str(b.get("name", "")), b.get("input"))
                    if tid not in seen_tool:
                        seen_tool.add(tid)
                        m.tool_calls += 1
            mid = msg.get("id") or e.get("requestId") or e.get("uuid")
            usage = msg.get("usage")
            if not isinstance(usage, dict) or mid in seen_msg:
                continue  # một message được ghi thành nhiều dòng, usage giống nhau
            seen_msg.add(mid)
            inp = int(usage.get("input_tokens") or 0)
            cr = int(usage.get("cache_read_input_tokens") or 0)
            cw = int(usage.get("cache_creation_input_tokens") or 0)
            m.api_calls += 1
            m.input_tokens += inp
            m.cache_read += cr
            m.cache_write += cw
            m.output_tokens += int(usage.get("output_tokens") or 0)
            if msg.get("model") and not str(msg["model"]).startswith("<"):
                m.models[str(msg["model"])] += 1
            ctx = inp + cr + cw
            if main and not e.get("isSidechain"):
                if not m.startup_context:
                    m.startup_context = ctx
                m.peak_context = max(m.peak_context, ctx)
        elif kind == "user" and main:
            blocks = _content(e)
            results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            for b in results:
                if b.get("is_error"):
                    m.tool_errors += 1
                    text = json.dumps(b.get("content"), ensure_ascii=False).lower()
                    if any(d in text for d in DENIED):
                        m.denied += 1
                        m.denied_cmds[denied_key(*uses.get(str(b.get("tool_use_id")), ("?", None)))] += 1
            if (not results and not e.get("isMeta") and not e.get("isSidechain")
                    and not e.get("isCompactSummary")):
                m.prompts += 1
        elif kind == "user":
            for b in _content(e):
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                    m.tool_errors += 1
        elif kind == "cost-state" and main:
            cost_state = e
    if cost_state:
        m.cost_usd = float(cost_state.get("totalCostUSD") or 0.0)
        m.api_ms = int(cost_state.get("totalAPIDuration") or 0)
        m.tool_ms = int(cost_state.get("totalToolDuration") or 0)
        m.lines_added = int(cost_state.get("totalLinesAdded") or 0)
        m.lines_removed = int(cost_state.get("totalLinesRemoved") or 0)


# ------------------------------------------------------------- office
@dataclass
class SessionRecord:
    office: str
    session: str
    agent: str
    ticket: str = ""
    stage: str = ""
    transcript: str = ""
    source: str = "hook"   # hook | run (dò từ lượt chạy của bộ điều phối)
    metrics: SessionMetrics | None = None

    @property
    def day(self) -> str:
        return self.metrics.started.strftime("%Y-%m-%d") if self.metrics and self.metrics.started else "?"


@dataclass
class Outcomes:
    tickets: int = 0
    done: int = 0
    qc_first_pass: int = 0
    qc_tickets: int = 0
    returned: int = 0
    questions: int = 0

    def add(self, o: Outcomes) -> None:
        for k, v in asdict(o).items():
            setattr(self, k, getattr(self, k) + v)


def _events(path: Path) -> list[dict]:
    return list(_read_jsonl(path))


def _transcript_for(session: str, cwd: str | None) -> Path | None:
    root = claude_dir() / "projects"
    if cwd:
        p = root / project_slug(cwd) / f"{session}.jsonl"
        if p.is_file():
            return p
    hits = list(root.glob(f"*/{session}.jsonl")) if root.is_dir() else []
    return hits[0] if hits else None


def _first_ts(path: Path) -> datetime | None:
    for e in _read_jsonl(path):
        ts = _ts(e.get("timestamp"))
        if ts:
            return ts
    return None


def _runs(office_dir: Path) -> list[dict]:
    out = []
    for f in sorted((office_dir / "runs").glob("*/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("cwd") and d.get("started"):
            out.append(d)
    return out


def match_runs(runs: list[dict], linked: set[str]) -> list[tuple[dict, str, Path]]:
    """Lượt chạy chưa có event session → (run, session id, transcript) theo cwd + giờ bắt đầu."""
    root = claude_dir() / "projects"
    cache: dict[str, list[tuple[datetime, Path]]] = {}
    taken = set(linked)
    out = []
    for run in sorted(runs, key=lambda r: r["started"]):
        started = _ts(run["started"])
        if not started:
            continue
        slug = project_slug(run["cwd"])
        if slug not in cache:
            files = sorted((root / slug).glob("*.jsonl")) if (root / slug).is_dir() else []
            cache[slug] = [(t, f) for f in files if (t := _first_ts(f))]
        best = None
        for t, f in cache[slug]:
            if f.stem in taken or not (started - RUN_MATCH_BEFORE <= t <= started + RUN_MATCH_AFTER):
                continue
            if best is None or abs(t - started) < abs(best[0] - started):
                best = (t, f)
        if best:
            taken.add(best[1].stem)
            out.append((run, best[1].stem, best[1]))
    return out


def collect(entry: OfficeEntry) -> tuple[list[SessionRecord], Outcomes]:
    """Mọi phiên đã biết của một office kèm số liệu, và kết quả ticket của office."""
    evs = _events(entry.events_path)
    sessions: dict[str, SessionRecord] = {}
    for e in evs:
        if e.get("type") != "session" or not e.get("session"):
            continue
        rec = sessions.get(e["session"])
        if rec is None:
            rec = sessions[e["session"]] = SessionRecord(entry.key, e["session"], str(e.get("agent", "")))
        rec.ticket = rec.ticket or str(e.get("ticket") or "")
        rec.stage = rec.stage or str(e.get("stage") or "")
        if not rec.transcript:
            t = e.get("transcript")
            p = Path(t) if t and Path(t).is_file() else _transcript_for(e["session"], e.get("cwd"))
            rec.transcript = str(p) if p else ""
    for run, sid, path in match_runs(_runs(entry.events_path.parent), set(sessions)):
        sessions[sid] = SessionRecord(entry.key, sid, str(run.get("agent", "")),
                                      str(run.get("ticket", "")), str(run.get("stage", "")),
                                      str(path), source="run")
    for rec in sessions.values():
        rec.metrics = parse_transcript(Path(rec.transcript)) if rec.transcript else None
    try:
        done = {t.key for t in entry.open().tickets if t.state == "done"}
    except Exception:  # noqa: BLE001 — đội hình/log lỗi: vẫn ra số liệu phiên
        done = None
    return list(sessions.values()), outcomes(evs, done)


def outcomes(evs: list[dict], done: set[str] | None = None) -> Outcomes:
    """Kết quả ticket. `done`: ticket đã xong theo trạng thái office (đọc bằng đội hình của
    office); không có thì chỉ tính các ticket có event ticket_done."""
    o = Outcomes()
    created = {e["ticket"] for e in evs if e.get("type") == "ticket_created" and e.get("ticket")}
    o.tickets = len(created)
    if done is None:
        done = {e["ticket"] for e in evs if e.get("type") == "ticket_done" and e.get("ticket")}
    o.done = len(done & created)
    first_qc: dict[str, str] = {}
    for e in evs:
        if e.get("type") == "qc_result" and e.get("ticket") and e["ticket"] not in first_qc:
            first_qc[e["ticket"]] = str(e.get("result", "")).upper()
    o.qc_tickets = len(first_qc)
    o.qc_first_pass = sum(1 for r in first_qc.values() if r == "PASS")
    o.returned = sum(1 for e in evs if e.get("type") == "ticket_returned")
    o.questions = sum(1 for e in evs if e.get("type") == "question_asked")
    return o


# ------------------------------------------------------------- gom nhóm
@dataclass
class Summary:
    key: str
    sessions: int = 0
    with_data: int = 0
    cost_usd: float = 0.0
    cost_unknown: int = 0
    tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    api_calls: int = 0
    prompts: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    denied: int = 0
    startup_sum: int = 0
    wall_s: float = 0.0
    api_ms: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    models: Counter = field(default_factory=Counter)
    denied_cmds: Counter = field(default_factory=Counter)
    outcomes: Outcomes | None = None

    def add(self, rec: SessionRecord) -> None:
        self.sessions += 1
        m = rec.metrics
        if not m:
            self.cost_unknown += 1
            return
        self.with_data += 1
        if m.cost_usd is None:
            self.cost_unknown += 1
        else:
            self.cost_usd += m.cost_usd
        for k in ("tokens", "input_tokens", "output_tokens", "cache_read", "cache_write",
                  "api_calls", "prompts", "tool_calls", "tool_errors", "denied", "wall_s",
                  "api_ms", "lines_added", "lines_removed"):
            setattr(self, k, getattr(self, k) + getattr(m, k))
        self.startup_sum += m.startup_context
        self.models.update(m.models)
        self.denied_cmds.update(m.denied_cmds)

    # chỉ số hiệu quả
    @property
    def cache_hit(self) -> float | None:
        ctx = self.input_tokens + self.cache_read + self.cache_write
        return self.cache_read / ctx if ctx else None

    @property
    def tool_error_rate(self) -> float | None:
        return self.tool_errors / self.tool_calls if self.tool_calls else None

    @property
    def avg_startup(self) -> float | None:
        return self.startup_sum / self.with_data if self.with_data else None

    @property
    def cost_per_session(self) -> float | None:
        known = self.with_data - (self.cost_unknown - (self.sessions - self.with_data))
        return self.cost_usd / known if known > 0 else None

    @property
    def cost_per_done(self) -> float | None:
        o = self.outcomes
        return self.cost_usd / o.done if o and o.done else None

    @property
    def lines_per_usd(self) -> float | None:
        return (self.lines_added + self.lines_removed) / self.cost_usd if self.cost_usd else None

    def to_json(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if k not in ("models", "denied_cmds", "outcomes")}
        d.update(models=dict(self.models), denied_cmds=dict(self.denied_cmds.most_common()), cache_hit=self.cache_hit,
                 tool_error_rate=self.tool_error_rate, avg_startup=self.avg_startup,
                 cost_per_session=self.cost_per_session, cost_per_done=self.cost_per_done,
                 lines_per_usd=self.lines_per_usd,
                 outcomes=asdict(self.outcomes) if self.outcomes else None)
        return d


def summarize(records: list[SessionRecord], by: str) -> list[Summary]:
    groups: dict[str, Summary] = {}
    for rec in records:
        key = (rec.day if by == "day" else
               f"{rec.office}/{rec.session[:8]}" if by == "session" else
               getattr(rec, by) or "-")
        groups.setdefault(key, Summary(key)).add(rec)
    return sorted(groups.values(), key=lambda s: s.key)


def since_filter(records: list[SessionRecord], days: int | None) -> list[SessionRecord]:
    if not days:
        return records
    cut = datetime.now() - timedelta(days=days)
    return [r for r in records if r.metrics and r.metrics.started and r.metrics.started >= cut]


def offices_for(building: Building, cwd: Path | None = None) -> list[OfficeEntry]:
    """Mọi office của tòa nhà; cộng office ở thư mục hiện tại nếu chưa có trong tòa nhà."""
    out = list(building.offices)
    cwd = (cwd or Path.cwd()).resolve()
    if (cwd / ".office" / "events.jsonl").is_file() and all(o.path.resolve() != cwd for o in out):
        out.append(OfficeEntry(key=cwd.name, name=cwd.name, path=cwd))
    return out


# ------------------------------------------------------------- hiển thị
def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def _usd(x: float | None, unknown: int = 0) -> str:
    return "-" if x is None else f"${x:.2f}" + ("*" if unknown else "")


def _tok(n: float | None) -> str:
    if n is None:
        return "-"
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else f"{n:.0f}"


def _dur(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}" if s >= 3600 else f"{s // 60}m{s % 60:02d}"


HEADER = (f"{'':<22} {'phiên':>5} {'chi phí':>9} {'$/phiên':>8} {'token':>7} {'cache':>6} "
          f"{'khởi đầu':>8} {'tool':>5} {'lỗi':>5} {'từ chối':>7} {'thời gian':>9} {'±dòng':>11}")


def format_row(s: Summary) -> str:
    return (f"{s.key[:22]:<22} {s.sessions:>5} {_usd(s.cost_usd, s.cost_unknown):>9} "
            f"{_usd(s.cost_per_session):>8} {_tok(s.tokens):>7} {_pct(s.cache_hit):>6} "
            f"{_tok(s.avg_startup):>8} {s.tool_calls:>5} {_pct(s.tool_error_rate):>5} "
            f"{s.denied:>7} {_dur(s.wall_s):>9} {f'+{s.lines_added}/-{s.lines_removed}':>11}")


def format_outcomes(s: Summary) -> str:
    o = s.outcomes
    if not o:
        return ""
    qc = f"{o.qc_first_pass}/{o.qc_tickets}" if o.qc_tickets else "-"
    return (f"  ticket xong {o.done}/{o.tickets} · {_usd(s.cost_per_done)}/ticket xong · "
            f"QC đạt lần đầu {qc} · trả lại {o.returned} · câu hỏi {o.questions} · "
            f"{'-' if s.lines_per_usd is None else f'{s.lines_per_usd:.0f}'} dòng/$"
            + (("\n  bị chặn nhiều nhất: " + ", ".join(f"{k} ×{n}" for k, n in
                                                     s.denied_cmds.most_common(6)))
               if s.denied_cmds else ""))


LEGEND = """\
chi phí: USD theo giá API do Claude Code tính (cost-state), * = có phiên chưa có số (đang chạy/bị kill)
token: tổng input+output+cache · cache: tỉ lệ token đọc từ cache (cao = rẻ hơn)
khởi đầu: context trung bình của lần gọi API đầu (system prompt, tool, MCP…; phiên gọn ≈ thấp)
lỗi: tỉ lệ tool lỗi · từ chối: tool bị chặn quyền · thời gian: tổng thời gian phiên"""
