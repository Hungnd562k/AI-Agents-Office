"""Bộ điều phối: agent rảnh tự nhận ticket và chạy lần lượt các stage của workflow.

Chỉ xử lý ticket giám đốc giao với "tự điều phối" (`ticket_created` có `auto: true`).
Mỗi nhịp `step()`:

- Ticket đang chờ ở stage S: lấy mỗi role của S một agent rảnh (agent không có lượt chạy
  nào và không đang làm/hỏi). Đủ người thì ghi `stage_started`, rồi chạy nền mỗi agent một
  phiên `claude -p` trong worktree riêng của ticket. Thiếu người thì chờ nhịp sau.
- Ticket đang chạy: khi mọi phiên của stage đã thoát
    - có phiên lỗi (mã ≠ 0)             → `ticket_blocked`
    - có `report_qc` FAIL ở stage này   → `ticket_returned` về stage code (tối đa max_rounds)
    - còn lại                           → `stage_finished` (stage cuối thì ticket xong)

Không giới hạn số phiên song song ngoài số agent rảnh. Ticket khác nhau ở worktree khác
nhau nên không sửa đè code của nhau. Mỗi lượt chạy được ghi ra `.office/runs/<ticket>/`
(pid, log, mã thoát), nên tắt TUI rồi mở lại vẫn theo dõi tiếp các phiên đang chạy.
Mỗi office chỉ một bộ điều phối (khóa `.office/dispatch.lock`).
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agents_office import events, launch, worktree
from agents_office.models import Stage, Status, Ticket
from agents_office.roster import Roster

RUNS_DIR = "runs"
LOCK_NAME = "dispatch.lock"
BUILD_ROLES = ("dev", "be", "fe")
BASE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "TodoWrite", "Skill",
              *(f"Bash({c}:*)" for c in ("git", "ls", "cat", "head", "tail", "wc", "find",
                                         "grep", "rg", "diff", "mkdir", "cd", "pwd"))]
# Lệnh chỉ đọc, vô hại: luôn cho phép (office.toml cũ không có) để agent khỏi bị chặn vặt.
READONLY_SHELL = ("which", "readlink", "realpath", "stat", "file", "basename", "dirname",
                  "cut", "tr", "sort", "uniq", "date", "true", "test")
# Model theo stage hoặc role (stage ưu tiên). Chỉ bước code dùng opus; kế hoạch, merge,
# review/test… dùng `model` mặc định (sonnet) cho đỡ tốn usage. Stage plan/merge đặt sonnet
# tường minh để role lead (opus cho việc khác) không kéo hai bước này lên opus.
DEFAULT_MODEL = "sonnet"
DEFAULT_MODELS = {"plan": "sonnet", "merge": "sonnet", "build": "opus", "lead": "opus",
                  "dev": "opus", "be": "opus", "fe": "opus"}
# effort mặc định của phiên chạy nền; "" = để Claude Code tự chọn (opus mặc định suy nghĩ nhiều)
DEFAULT_EFFORT = "medium"


@dataclass
class DispatchConfig:
    auto: bool = False                 # ticket mới mặc định tự điều phối
    permission_mode: str = "acceptEdits"
    isolation: str = "worktree"
    allowed_tools: list[str] = field(default_factory=lambda: list(BASE_TOOLS))
    max_rounds: int = 3                # số lần QC/review FAIL tối đa trước khi BLOCKED
    branch_prefix: str = "agent/"
    main_branch: str = ""
    claude: str = "claude"
    # phiên gọn (xem launch.Lean): tắt bằng `lean = false` trong [dispatch]
    lean: bool = True
    model: str = DEFAULT_MODEL
    models: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MODELS))
    effort: str = DEFAULT_EFFORT
    skills: bool = True
    setting_sources: str = "project,local"
    disallowed_tools: list[str] = field(
        default_factory=lambda: list(launch.Lean.disallowed_tools))
    cache_ttl: str = launch.Lean.cache_ttl

    def lean_for(self, stage: str, role: str) -> launch.Lean | None:
        if not self.lean:
            return None
        model = self.models.get(stage) or self.models.get(role) or self.model
        return launch.Lean(model=model, effort=self.effort, skills=self.skills,
                           setting_sources=self.setting_sources,
                           disallowed_tools=tuple(self.disallowed_tools),
                           cache_ttl=self.cache_ttl)


def load_config(office_path: Path) -> DispatchConfig:
    """Đọc [dispatch] trong .office/office.toml; chưa thiết lập thì dùng mặc định an toàn.

    Phiên gọn (mặc định bật cho mọi office), chỉnh trong [dispatch]:
      lean = true | false          model = "sonnet"        effort = "medium" ("" = mặc định CC)
      skills = true                setting_sources = "project,local"
      disallowed_tools = ["Bash(claude:*)"]
      cache_ttl = "5m"             # "1h": cache sống lâu hơn (ghi đắt hơn); "": mặc định Claude Code
      [dispatch.models]  plan = "sonnet"  build = "opus"  reviewer = "sonnet" …  (stage hoặc role)
    """
    try:
        d = tomllib.loads((office_path / ".office" / "office.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return DispatchConfig()
    dp, o = d.get("dispatch", {}), d.get("office", {})
    tools = list(dp.get("allowed_tools") or BASE_TOOLS)
    tools += [t for t in dp.get("extra_tools", []) if t not in tools]
    if any(t.startswith("Bash(") for t in tools):
        tools += [t for t in (f"Bash({c}:*)" for c in READONLY_SHELL) if t not in tools]
    return DispatchConfig(auto=bool(dp.get("auto", True)),
                          permission_mode=dp.get("permission_mode", "acceptEdits"),
                          isolation=dp.get("isolation", "worktree"), allowed_tools=tools,
                          max_rounds=int(dp.get("max_rounds", 3)),
                          branch_prefix=o.get("branch_prefix", "agent/"),
                          main_branch=o.get("main_branch", ""),
                          claude=dp.get("claude", "claude"),
                          lean=bool(dp.get("lean", True)),
                          model=str(dp.get("model") or DEFAULT_MODEL),
                          models={**DEFAULT_MODELS, **{str(k): str(v) for k, v in
                                                       (dp.get("models") or {}).items()}},
                          effort=str(dp.get("effort", DEFAULT_EFFORT)),
                          skills=bool(dp.get("skills", True)),
                          setting_sources=str(dp.get("setting_sources", "project,local")),
                          disallowed_tools=list(dp.get("disallowed_tools",
                                                       launch.Lean.disallowed_tools)),
                          cache_ttl=str(dp.get("cache_ttl", launch.Lean.cache_ttl)))


# ------------------------------------------------------------- lượt chạy
@dataclass(frozen=True)
class Run:
    ticket: str
    stage: str
    attempt: int
    agent: str
    pid: int
    path: Path  # file .json; cùng tên .log (output) và .exit (mã thoát)

    @property
    def log(self) -> Path:
        return self.path.with_suffix(".log")

    @property
    def exit_file(self) -> Path:
        return self.path.with_suffix(".exit")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class RunStore:
    def __init__(self, office_dir: Path) -> None:
        self.root = office_dir / RUNS_DIR
        self._children: dict[Path, subprocess.Popen] = {}  # phiên do tiến trình này mở

    def records(self, ticket: str, stage: str | None = None,
                attempt: int | None = None) -> list[Run]:
        out = []
        for f in sorted((self.root / ticket).glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            run = Run(d["ticket"], d["stage"], int(d["attempt"]), d["agent"], int(d["pid"]), f)
            if (stage is None or run.stage == stage) and (attempt is None or run.attempt == attempt):
                out.append(run)
        return out

    def all_records(self) -> list[Run]:
        if not self.root.is_dir():
            return []
        return [r for d in sorted(self.root.iterdir()) if d.is_dir() for r in self.records(d.name)]

    def exit_code(self, run: Run) -> int | None:
        """None: đang chạy. -1: tiến trình mất mà không để lại mã thoát (bị kill…)."""
        child = self._children.get(run.path)
        if child is not None and child.poll() is None:
            return None
        try:
            return int(run.exit_file.read_text().strip())
        except (OSError, ValueError):
            pass
        if child is None and _alive(run.pid):
            return None
        return -1

    def start(self, plan: launch.LaunchPlan, *, stage: str, attempt: int) -> Run:
        folder = self.root / plan.ticket
        folder.mkdir(parents=True, exist_ok=True)
        stem = folder / f"{stage}-{attempt}-{plan.agent}"
        record = stem.with_suffix(".json")
        for suffix in (".exit", ".log"):
            stem.with_suffix(suffix).unlink(missing_ok=True)
        cmd = [sys.executable, "-m", "agents_office", "run-agent",
               str(stem.with_suffix(".exit")), "--", *plan.argv]
        env = {**os.environ, **plan.env, **plan.secret_env}
        with open(stem.with_suffix(".log"), "wb") as log:
            child = subprocess.Popen(cmd, cwd=plan.cwd, env=env, stdout=log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     start_new_session=True)  # sống tiếp khi TUI tắt
        self._children[record] = child
        record.write_text(json.dumps({
            "ticket": plan.ticket, "stage": stage, "attempt": attempt, "agent": plan.agent,
            "pid": child.pid, "cwd": str(plan.cwd or ""),
            "started": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False))
        return Run(plan.ticket, stage, attempt, plan.agent, child.pid, record)


def _is_stream_json(cmd: list[str]) -> bool:
    return any(a == "--output-format" and b == "stream-json" for a, b in zip(cmd, cmd[1:]))


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def format_stream_event(event: dict) -> str | None:
    """Một sự kiện stream-json của `claude -p` → dòng dễ đọc cho `.log`; None: bỏ qua."""
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        return f"[phiên] model={event.get('model', '?')} cwd={event.get('cwd', '?')}"
    if kind == "assistant":
        out = []
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text", "")).strip():
                out.append(str(block["text"]).rstrip())
            elif block.get("type") == "tool_use":
                args = json.dumps(block.get("input"), ensure_ascii=False)
                out.append(f"→ {block.get('name', '?')} {_clip(args, 160)}")
        return "\n".join(out) or None
    if kind == "user":
        content = (event.get("message") or {}).get("content")
        errors = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"
                  and b.get("is_error")] if isinstance(content, list) else []
        return "\n".join(f"  ✗ lỗi tool: {_clip(b.get('content', ''))}" for b in errors) or None
    if kind == "result":
        head = (f"[kết thúc] {event.get('subtype', '?')}"
                f"{' (lỗi)' if event.get('is_error') else ''} · {event.get('num_turns', '?')} lượt"
                f" · {event.get('duration_ms', 0) / 1000:.0f}s")
        if isinstance(event.get("total_cost_usd"), (int, float)):
            head += f" · ${event['total_cost_usd']:.4f}"
        body = event.get("result")
        return head + (f"\n{body}" if isinstance(body, str) and body.strip() else "")
    if kind == "rate_limit_event":
        from agents_office import usage
        info = event.get("rate_limit_info")
        info = info if isinstance(info, dict) else {}
        snap = usage.parse_stream_event(event)
        parts = [f"{label} {w.used_percentage:.0f}%"
                 for label, w in (("5h", snap and snap.five_hour), ("tuần", snap and snap.seven_day))
                 if w is not None]
        return (f"[usage] {info.get('status', '?')} · {' · '.join(parts) or 'không có số liệu'}"
                f" (rateLimitType={info.get('rateLimitType', '?')})")
    return None


def _record_usage(event: dict) -> None:
    from agents_office import usage
    snap = usage.parse_stream_event(event)
    if snap is None:
        return
    try:
        usage.update(snap)
    except OSError:  # không ghi được usage thì thôi, không làm chết phiên
        pass


def _run_stream_json(cmd: list[str]) -> int:
    """Chạy claude với stdout là stream-json: ghi usage, chuyển từng sự kiện thành dòng dễ đọc.

    stderr của claude đi thẳng vào stdout/stderr của run-agent (tức `.log`), như trước."""
    child = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    assert child.stdout is not None
    # .log luôn là UTF-8, không phụ thuộc locale (locale ascii làm mất dòng tiếng Việt)
    out = getattr(sys.stdout, "buffer", None)
    for raw in child.stdout:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            text = line  # không phải JSON: ghi nguyên văn
        else:
            try:
                _record_usage(event)
            except Exception:  # noqa: BLE001 — usage lỗi không được làm hỏng log/phiên
                pass
            try:
                text = format_stream_event(event)
            except Exception:  # noqa: BLE001
                text = line
        if text is not None:
            try:
                if out is not None:
                    out.write((text + "\n").encode("utf-8", errors="replace"))
                    out.flush()
                else:
                    sys.stdout.write(text + "\n")
                    sys.stdout.flush()
            except (OSError, ValueError):
                pass
    child.stdout.close()
    return child.wait()


def run_agent(argv: list[str]) -> int:
    """`agents-office run-agent EXIT_FILE -- cmd…`: chạy cmd, ghi mã thoát ra EXIT_FILE."""
    if len(argv) < 3 or argv[1] != "--":
        print("dùng: run-agent EXIT_FILE -- cmd…", file=sys.stderr)
        return 2
    exit_file, cmd = Path(argv[0]), argv[2:]
    try:
        rc = _run_stream_json(cmd) if _is_stream_json(cmd) else subprocess.run(cmd).returncode
    except OSError as e:
        print(f"không chạy được {cmd[0]}: {e}", file=sys.stderr)
        rc = 127
    tmp = exit_file.with_suffix(".exit.tmp")
    tmp.write_text(str(rc))
    tmp.replace(exit_file)
    return rc


# ------------------------------------------------------------ điều phối
# Quy tắc tiết kiệm usage chung cho mọi bước: mỗi lượt gửi lại toàn bộ context, nên ít lượt
# và context nhỏ là đỡ tốn nhất.
FRUGAL_RULES = (
    "Tiết kiệm usage: gom mọi tool call độc lập (đọc nhiều file, nhiều Edit) vào cùng một lượt; "
    "tìm vị trí bằng Grep/`grep -n` rồi Read có offset/limit, không đọc cả file dài khi chỉ cần "
    "một đoạn; không đọc lại thứ đã có trong context hoặc trong bàn giao; chạy test hẹp khi "
    "đang sửa, cả bộ test một lần trước khi commit.")
# Chỉ dẫn riêng theo stage (khóa là Stage.key); stage khác chỉ dùng FRUGAL_RULES.
STAGE_RULES = {
    "plan": ("Kế hoạch là bàn giao cho bước code: ghi rõ file:dòng, tên/chữ ký hàm cần sửa hoặc "
             "thêm, test cần viết, để bước code không phải dò lại. Giữ ngắn gọn, đủ dùng."),
    "build": ("Đọc kế hoạch trước; chỉ đọc những đoạn kế hoạch chỉ ra (offset/limit), không "
              "đọc lại toàn bộ file mà kế hoạch đã tóm tắt."),
    "merge": ("Chỉ tích hợp: kiểm tra nhánh, chạy test, merge. Nhận xét review/QC chỉ tự sửa "
              "nếu vài dòng và hiển nhiên; việc lớn hơn thì ghi vào summary, không tự code."),
}


def stage_prompt(t: Ticket, stage: Stage, task: str, qc: bool) -> str:
    report = ("report_qc(PASS|FAIL, evidence) rồi report_done(summary)" if qc
              else "report_done(summary)")
    rules = " ".join(r for r in (STAGE_RULES.get(stage.key), FRUGAL_RULES) if r)
    return (f"Bạn được giao bước «{stage.label}» của ticket {t.key}: {task}.\n"
            f"Yêu cầu, quyết định đã chốt và bàn giao của các bước trước nằm ở phần "
            f"\"# Ticket {t.key}\" cuối system prompt. Chỉ làm phần việc của vai trò bạn ở "
            f"bước này, làm trong thư mục hiện tại.\n"
            f"{rules}\n"
            f"Xong thì gọi {report}: summary là bàn giao cho bước sau (commit SHA, file đã sửa, "
            f"kết quả build/test, việc còn dở). Lệnh nào bị từ chối quyền thì ghi rõ lệnh đó "
            f"trong summary. Sau đó kết thúc bằng đúng một dòng, không tóm tắt lại summary.")


Spawner = Callable[[launch.LaunchPlan, str, int], Run]


class Dispatcher:
    def __init__(self, office_path: Path, key: str, events_path: Path, roster: Roster, *,
                 config: DispatchConfig | None = None, spawn: Spawner | None = None,
                 prepare: Callable[..., tuple[Path, str]] = worktree.prepare) -> None:
        self.office_path = Path(office_path)
        self.key = key
        self.events_path = Path(events_path).resolve()
        self.office_dir = self.events_path.parent
        self.roster = roster
        self.config = config or load_config(self.office_path)
        self.office = events.EventLogOffice(self.events_path, roster=roster)
        self.store = RunStore(self.office_dir)
        self._spawn = spawn or (lambda plan, stage, attempt:
                                self.store.start(plan, stage=stage, attempt=attempt))
        self._prepare = prepare
        self._cwd: dict[str, Path] = {}
        self._lock_file = None

    # ------------------------------------------------------------- khóa
    def acquire(self) -> bool:
        """Giữ khóa của office; False nếu đã có bộ điều phối khác (TUI khác, CLI…)."""
        self.office_dir.mkdir(parents=True, exist_ok=True)
        f = open(self.office_dir / LOCK_NAME, "a+")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.close()
            return False
        self._lock_file = f
        return True

    def release(self) -> None:
        if self._lock_file:
            self._lock_file.close()
            self._lock_file = None

    # ------------------------------------------------------------- nhịp
    def step(self) -> list[str]:
        """Một nhịp điều phối; trả các dòng thông báo (text thường)."""
        self.office.tick()
        out: list[str] = []
        busy = {r.agent for r in self.store.all_records() if self.store.exit_code(r) is None}
        for t in list(self.office.tickets):
            if not t.auto or t.state in ("done", "blocked"):
                continue
            if t.state == "waiting":
                out += self._start_stage(t, busy)
            elif t.state == "active":
                out += self._check_stage(t)
        return out

    def _emit(self, type_: str, **fields) -> None:
        events.append_event(self.events_path, type_, by="dispatcher", **fields)
        self.office.tick()

    def _roles(self, t: Ticket, stage: Stage) -> list[str]:
        roles = []
        for r in stage.roles:
            roles += [s for s in t.scope if s in self.roster.roles] if r == "@scope" else [r]
        staffed = {a.role.key for a in self.office.agents}
        return [r for r in dict.fromkeys(roles) if r in staffed]

    def _free_agent(self, role: str, busy: set[str]) -> str | None:
        for a in self.office.agents:
            if a.role.key == role and a.id not in busy \
                    and a.status not in (Status.WORKING, Status.ASKING):
                return a.id
        return None

    def _workdir(self, t: Ticket) -> Path:
        if self.config.isolation != "worktree":
            return self.office_path
        if t.key not in self._cwd:
            self._cwd[t.key], _ = self._prepare(
                self.office_path, self.key, t.key, branch_prefix=self.config.branch_prefix,
                main_branch=self.config.main_branch)
        return self._cwd[t.key]

    def _start_stage(self, t: Ticket, busy: set[str]) -> list[str]:
        stage = self.roster.stages[t.stage]
        roles = self._roles(t, stage)
        if not roles:  # stage không có ai trong đội hình: bỏ qua
            self._emit("stage_finished", ticket=t.key)
            return [f"{t.key}: bỏ qua {stage.label} (đội hình không có người)"]
        picked: list[str] = []
        for role in roles:
            aid = self._free_agent(role, busy | set(picked))
            if aid is None:
                return []  # chờ agent rảnh
            picked.append(aid)
        try:
            cwd = self._workdir(t)
        except (worktree.WorktreeError, OSError, subprocess.SubprocessError) as e:
            self._emit("ticket_blocked", ticket=t.key, reason=f"không tạo được worktree: {e}")
            return [f"{t.key}: BLOCKED, không tạo được worktree"]
        self._emit("stage_started", ticket=t.key, stage=stage.key, assignees=picked)
        attempt = self.office.ticket(t.key).stage_runs.get(stage.key, 1)
        for aid in picked:
            role = self.office.agent(aid).role.key
            prompt = stage_prompt(t, stage, self.roster.task_for(stage, role),
                                  qc=role in launch.QC_ROLES)
            plan = launch.build_plan(aid, t.key, self.events_path, roster=self.roster,
                                     prompt=prompt, cwd=cwd, claude=self.config.claude,
                                     stage=stage.key, allowed_tools=self.config.allowed_tools,
                                     permission_mode=self.config.permission_mode,
                                     lean=self.config.lean_for(stage.key, role),
                                     project=self.office_path)
            try:
                self._spawn(plan, stage.key, attempt)
            except OSError as e:
                self._emit("ticket_blocked", ticket=t.key, reason=f"không chạy được claude: {e}")
                return [f"{t.key}: BLOCKED, không chạy được claude"]
            busy.add(aid)
        names = ", ".join(self.office.agent(a).name for a in picked)
        return [f"{t.key} → {stage.label}: {names}"]

    def _build_stage(self, before: int) -> Stage | None:
        for st in reversed(self.roster.stages[:before]):
            if "@scope" in st.roles or set(st.roles) & set(BUILD_ROLES) or st.key == "build":
                return st
        return None

    def _check_stage(self, t: Ticket) -> list[str]:
        stage = self.roster.stages[t.stage]
        runs = self.store.records(t.key, stage.key, t.stage_runs.get(stage.key, 0))
        if not runs:
            return []  # stage không do bộ điều phối mở (giám đốc tự launch…)
        codes = [self.store.exit_code(r) for r in runs]
        if any(c is None for c in codes):
            return []
        failed = [(r, c) for r, c in zip(runs, codes) if c != 0]
        if failed:
            why = "; ".join(f"{self.office.agent(r.agent).name} thoát mã {c} "
                            f"(log: {r.log})" for r, c in failed)
            self._emit("ticket_blocked", ticket=t.key, reason=why)
            return [f"{t.key}: BLOCKED ở {stage.label}"]
        if t.last_qc == "FAIL":
            back = self._build_stage(t.stage)
            if back is None or t.qc_fails >= self.config.max_rounds:
                self._emit("ticket_blocked", ticket=t.key,
                           reason=f"{stage.label} FAIL {t.qc_fails} lần, cần giám đốc xem")
                return [f"{t.key}: BLOCKED sau {t.qc_fails} lần FAIL"]
            self._emit("ticket_returned", ticket=t.key, stage=back.key,
                       reason=f"{stage.label} FAIL (vòng {t.qc_fails})")
            return [f"{t.key}: {stage.label} FAIL → quay lại {back.label}"]
        self._emit("stage_finished", ticket=t.key)
        return [f"{t.key}: xong {stage.label}"]


# ----------------------------------------------------------- chạy nền
class DispatchThread(threading.Thread):
    """Chạy `Dispatcher.step()` định kỳ trong một thread (dùng trong TUI tòa nhà)."""

    def __init__(self, dispatcher: Dispatcher, interval: float = 2.0,
                 on_message: Callable[[str], None] | None = None) -> None:
        super().__init__(daemon=True, name=f"dispatch-{dispatcher.key}")
        self.dispatcher = dispatcher
        self.interval = interval
        self.on_message = on_message
        self.stop_event = threading.Event()

    def run(self) -> None:
        try:
            while not self.stop_event.is_set():
                try:
                    for line in self.dispatcher.step():
                        if self.on_message:
                            self.on_message(line)
                except Exception as e:  # noqa: BLE001 — một nhịp lỗi không được giết thread
                    if self.on_message:
                        self.on_message(f"lỗi điều phối: {e}")
                self.stop_event.wait(self.interval)
        finally:
            self.dispatcher.release()

    def stop(self) -> None:
        self.stop_event.set()
