"""Dòng lệnh.

  agents-office                         # tòa nhà: mỗi tầng là một office (bộ service)
  agents-office --demo                  # một office dữ liệu giả lập
  agents-office --events [PATH]         # vào thẳng một office đọc event log
  agents-office building [list|add|remove]  # quản lý các office trong tòa nhà
  agents-office emit TYPE k=v ...       # agent/hook ghi một event
  agents-office ask --ticket … --agent … --topic … --location … --issue … -o A -o B
                                        # hỏi giám đốc, chờ và in câu trả lời ra stdout
  agents-office answer QID "câu trả lời"  # giám đốc trả lời không qua UI
  agents-office launch a4 [--office KEY] [--ticket T] [-p PROMPT] [-- claude args]
                                        # mở phiên Claude Code dưới danh nghĩa nhân viên a4
                                        # (không --ticket: tự tạo ticket theo phiên)
  agents-office ticket "tiêu đề" [-d MÔ TẢ] [--auto] [--office KEY]
                                        # giao việc không qua UI (--auto: tự điều phối)
  agents-office dispatch [--office KEY] [--once]
                                        # chạy bộ điều phối không cần TUI (mặc định: mọi office)
  agents-office roster [--init]         # xem đội hình / tạo .office/roster.toml mẫu
  agents-office usage [--install-statusline [--force]]
                                        # xem usage 5h/tuần / gắn statusLine toàn cục
  agents-office hook | mcp | statusline # Claude Code tự gọi (do launch cấu hình)

Đường dẫn log: --events, hoặc biến môi trường AGENTS_OFFICE_EVENTS.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agents_office import events
from agents_office.building import BuildingError, OfficeEntry, load_building, save_building, slug
from agents_office.roster import DEFAULT_ROSTER_PATH, RosterError, resolve_roster, roster_template

EXIT_TIMEOUT = 2


def _parse_value(raw: str):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _parse_fields(pairs: list[str]) -> dict:
    fields = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise SystemExit(f"field phải có dạng key=value: {pair!r}")
        fields[key] = _parse_value(value)
    return fields


def _path(args) -> Path:
    return Path(args.events) if args.events else events.default_path()


def cmd_ui(args) -> int:
    from agents_office.app import AgentsOfficeApp

    if args.ui_events is None and not args.demo:
        from agents_office.building_app import BuildingApp
        try:
            building = load_building(args.building)
        except BuildingError as e:
            print(f"lỗi: {e}", file=sys.stderr)
            return 1
        BuildingApp(building).run()
        return 0

    office = None
    if args.ui_events is not None:
        try:
            roster = resolve_roster(args.roster)
        except RosterError as e:
            print(f"lỗi: {e}", file=sys.stderr)
            return 1
        office = events.EventLogOffice(args.ui_events or events.default_path(), roster=roster)
    elif args.roster:
        print("chú ý: --roster chỉ áp dụng khi chạy với --events; --demo dùng đội hình mặc định",
              file=sys.stderr)
    AgentsOfficeApp(office).run()
    return 0


def cmd_emit(args) -> int:
    fields = _parse_fields(args.fields)
    if args.json:
        fields.update(json.loads(args.json))
    try:
        event = events.append_event(_path(args), args.type, by=args.by, **fields)
    except ValueError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    print(json.dumps(event, ensure_ascii=False))
    return 0


def cmd_ask(args) -> int:
    snippet = Path(args.snippet_file).read_text() if args.snippet_file else (args.snippet or "")
    try:
        res = events.ask(_path(args), ticket=args.ticket, agent=args.agent, topic=args.topic,
                         location=args.location, issue=args.issue, options=args.option,
                         suggested=args.suggested, snippet=snippet, blocking=args.blocking,
                         stage=args.stage, qid=args.id, wait=not args.no_wait,
                         timeout=args.timeout)
    except ValueError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    if res.reused:
        print(f"{res.question}: dùng lại quyết định đã chốt", file=sys.stderr)
        print(res.answer)
        return 0
    print(res.question, file=sys.stderr)
    if args.no_wait:
        print(res.question)
        return 0
    if res.answer is None:
        print(f"{res.question}: hết thời gian chờ, chưa có câu trả lời", file=sys.stderr)
        return EXIT_TIMEOUT
    print(res.answer)
    return 0


def cmd_answer(args) -> int:
    events.append_event(_path(args), "question_answered", by="director",
                        question=args.question, answer=args.text)
    return 0


def cmd_hook(args) -> int:
    from agents_office import hooks
    return hooks.run()


def cmd_statusline(args) -> int:
    """statusLine của Claude Code: ghi snapshot usage nếu có, in một dòng. Luôn exit 0."""
    text = "agents-office"
    try:
        from agents_office import usage
        try:
            payload = json.loads(sys.stdin.read() or "null")
        except (ValueError, OSError):
            payload = None
        snap = usage.parse_statusline(payload)
        if snap is not None:
            try:
                usage.save(snap)
            except OSError:
                pass
        text = usage.statusline_text(payload, snap)
    except Exception:  # statusline không được làm hỏng phiên claude
        pass
    try:
        print(text, flush=True)
    except OSError:
        pass
    return 0


def cmd_usage(args) -> int:
    from agents_office import usage
    if args.install_statusline:
        try:
            print(usage.install_statusline(force=args.force))
        except usage.InstallError as e:
            print(f"lỗi: {e}", file=sys.stderr)
            return 1
        return 0
    print(usage.describe(usage.load()))
    return 0


def cmd_metrics(args) -> int:
    from agents_office import metrics
    try:
        b = load_building(args.building)
    except BuildingError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    offices = metrics.offices_for(b)
    if args.office:
        offices = [o for o in offices if o.key == args.office]
        if not offices:
            print(f"lỗi: không có office '{args.office}'", file=sys.stderr)
            return 1
    if not offices:
        print("chưa có office nào: agents-office building add PATH", file=sys.stderr)
        return 1
    per_office: list[tuple] = []
    every = []
    total_out = metrics.Outcomes()
    for o in offices:
        records, outcomes = metrics.collect(o)
        records = metrics.since_filter(records, args.days)
        every += records
        total_out.add(outcomes)
        per_office.append((o, records, outcomes))
    if args.json:
        out = {"offices": {}, "global": None}
        for o, records, outcomes in per_office:
            s = metrics.Summary(o.key)
            for r in records:
                s.add(r)
            s.outcomes = outcomes
            out["offices"][o.key] = {
                "summary": s.to_json(),
                "groups": [g.to_json() for g in metrics.summarize(records, args.by)]}
        g = metrics.Summary("global")
        for r in every:
            g.add(r)
        g.outcomes = total_out
        out["global"] = g.to_json()
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
        return 0
    span = f"{args.days} ngày gần nhất" if args.days else "toàn bộ"
    print(f"Hiệu quả phiên làm việc · {b.name} · {span} · nhóm theo {args.by}\n")
    for o, records, outcomes in per_office:
        print(f"■ {o.name} ({o.key})")
        print("  " + metrics.HEADER)
        groups = metrics.summarize(records, args.by) if args.by != "office" else []
        for g in groups:
            print("  " + metrics.format_row(g))
        s = metrics.Summary("cộng" if groups else o.key)
        for r in records:
            s.add(r)
        s.outcomes = outcomes
        print("  " + metrics.format_row(s))
        print(metrics.format_outcomes(s))
        print()
    # luôn có khối toàn tòa nhà (cộng mọi office)
    g = metrics.Summary("TOÀN TÒA NHÀ")
    for r in every:
        g.add(r)
    g.outcomes = total_out
    print("■ Toàn tòa nhà")
    print("  " + metrics.HEADER)
    print("  " + metrics.format_row(g))
    print(metrics.format_outcomes(g))
    if g.models:
        print("  model: " + ", ".join(f"{m} ×{n}" for m, n in g.models.most_common()))
    print()
    print(metrics.LEGEND)
    return 0


def cmd_mcp(args) -> int:
    from agents_office import mcp_server
    mcp_server.main()
    return 0


def cmd_launch(args) -> int:
    from agents_office import launch
    path = _path(args)
    extra = args.claude_args
    cwd = Path(args.cwd) if args.cwd else None
    try:
        if args.office:  # log, đội hình và thư mục lấy theo office trong tòa nhà
            entry = load_building(args.building).get(args.office)
            path = Path(args.events) if args.events else entry.events_path
            roster = resolve_roster(args.roster) if args.roster else entry.load_roster()
            cwd = cwd or entry.path
        else:
            roster = resolve_roster(args.roster)
        plan = launch.build_plan(args.agent, args.ticket, path, roster=roster,
                                 prompt=args.print, cwd=cwd, claude=args.claude, extra=extra,
                                 stream_json=False)  # người đọc output trên terminal
    except ValueError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    if args.dry_run:
        print(json.dumps({"cwd": str(plan.cwd) if plan.cwd else None, "env": plan.env,
                          "secret_env": {k: "***" for k in plan.secret_env},
                          "office_doc": str(plan.office_doc) if plan.office_doc else None,
                          "ticket": plan.ticket, "session": plan.session is not None,
                          "argv": plan.argv}, ensure_ascii=False, indent=2))
        return 0
    if plan.session:
        launch.open_session_ticket(plan, path)
        print(f"ticket theo phiên: {plan.ticket}", file=sys.stderr)
    else:
        launch.warn_if_unknown_ticket(path, plan.ticket)
    launch.execute(plan)
    return 0  # không tới đây: execute thay tiến trình


def _office_target(args):
    """(events_path, roster, entry|None) theo --office hoặc --events/--roster."""
    if getattr(args, "office", None):
        entry = load_building(args.building).get(args.office)
        return (Path(args.events) if args.events else entry.events_path), entry.load_roster(), entry
    return _path(args), resolve_roster(getattr(args, "roster", None)), None


def cmd_ticket(args) -> int:
    try:
        path, roster, _ = _office_target(args)
    except (BuildingError, RosterError) as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    office = events.EventLogOffice(path, roster=roster)
    t = office.new_ticket(args.title, description=args.description or "", auto=args.auto,
                          scope=tuple(args.scope or ["be"]))
    print(t.key)
    return 0


def cmd_dispatch(args) -> int:
    import time

    from agents_office.dispatch import Dispatcher
    try:
        building = load_building(args.building)
        entries = [building.get(args.office)] if args.office else building.offices
    except BuildingError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    dispatchers = []
    for e in entries:
        try:
            d = Dispatcher(e.path, e.key, e.events_path, e.load_roster())
        except (RosterError, OSError) as err:
            print(f"{e.key}: bỏ qua ({err})", file=sys.stderr)
            continue
        if not d.acquire():
            print(f"{e.key}: đã có bộ điều phối khác (TUI tòa nhà?), bỏ qua", file=sys.stderr)
            continue
        dispatchers.append(d)
    if not dispatchers:
        print("không có office nào để điều phối", file=sys.stderr)
        return 1
    print("điều phối: " + ", ".join(d.key for d in dispatchers) + " (Ctrl+C để dừng)",
          file=sys.stderr)
    try:
        while True:
            for d in dispatchers:
                for line in d.step():
                    print(f"[{d.key}] {line}", flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        for d in dispatchers:
            d.release()


def cmd_building(args) -> int:
    try:
        b = load_building(args.building)
    except BuildingError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    if args.action == "add":
        root = Path(args.path).expanduser().resolve()
        if not root.is_dir():
            print(f"lỗi: không có thư mục {root}", file=sys.stderr)
            return 1
        key = args.key or slug(root.name)
        if any(o.key == key for o in b.offices):
            print(f"lỗi: office '{key}' đã có (dùng --key khác)", file=sys.stderr)
            return 1
        entry = OfficeEntry(key=key, name=args.name or root.name, path=root,
                            project=args.project or "",
                            events=Path(args.office_events).resolve() if args.office_events else None,
                            roster=Path(args.office_roster).resolve() if args.office_roster else None)
        try:
            entry.load_roster()
        except RosterError as e:
            print(f"lỗi: {e}", file=sys.stderr)
            return 1
        b.offices.append(entry)
        target = save_building(b)
        print(f"đã thêm '{key}' vào tầng {len(b.offices)} ({target})")
        return 0
    if args.action == "remove":
        before = len(b.offices)
        b.offices = [o for o in b.offices if o.key != args.key]
        if len(b.offices) == before:
            print(f"lỗi: không có office '{args.key}'", file=sys.stderr)
            return 1
        save_building(b)
        print(f"đã xóa '{args.key}' (event log và đội hình của nó vẫn giữ nguyên)")
        return 0
    print(f"{b.name} ({b.source})")
    if not b.offices:
        print("  chưa có office nào: agents-office building add PATH --project \"mô tả\"")
    for i, o in reversed(list(enumerate(b.offices, 1))):
        try:
            team = o.load_roster().name
        except RosterError as e:
            team = f"lỗi đội hình: {e}"
        print(f"\n  Tầng {i}  {o.key:<12} {o.name}")
        print(f"          dự án:    {o.project or '(chưa mô tả)'}")
        print(f"          thư mục:  {o.path}")
        print(f"          workflow: {team}")
    return 0


def cmd_roster(args) -> int:
    if args.init is not None:
        target = Path(args.init or DEFAULT_ROSTER_PATH)
        if target.exists() and not args.force:
            print(f"{target} đã tồn tại (dùng --force để ghi đè)", file=sys.stderr)
            return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(roster_template(), encoding="utf-8")
        print(f"đã tạo {target}")
        return 0
    try:
        roster = resolve_roster(args.roster)
    except RosterError as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    print(f"Đội hình: {roster.name} ({roster.source or 'mặc định trong code'})")
    print("Pipeline: " + " → ".join(f"{s.label}[{','.join(s.roles)}]" for s in roster.stages))
    for room in roster.rooms:
        print(f"\n{room}")
        for a in roster.build_agents():
            if a.room == room:
                print(f"  {a.id:<8} {a.name:<10} {a.role.label:<8} {a.role.title}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agents-office", description="AI Agents Office")
    p.add_argument("--events", dest="ui_events", nargs="?", const="", default=None,
                   metavar="PATH", help="chạy UI trên event log thay vì giả lập")
    p.add_argument("--roster", metavar="TOML", help="file đội hình (mặc định .office/roster.toml)")
    p.add_argument("--demo", action="store_true", help="vào thẳng một office dữ liệu giả lập")
    p.add_argument("--building", metavar="TOML", help="file tòa nhà (mặc định "
                   "$AGENTS_OFFICE_BUILDING hoặc ~/.config/agents-office/building.toml)")
    p.set_defaults(func=cmd_ui)
    sub = p.add_subparsers(dest="cmd")

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--events", metavar="PATH",
                        help=f"file log (mặc định ${events.ENV_PATH} hoặc {events.DEFAULT_PATH})")

    sp = sub.add_parser("emit", help="ghi một event")
    common(sp)
    sp.add_argument("type", choices=sorted(events.REQUIRED))
    sp.add_argument("fields", nargs="*", metavar="key=value",
                    help="giá trị được parse như JSON nếu được (true, 3, [\"a1\"])")
    sp.add_argument("--json", help="thêm field từ một object JSON")
    sp.add_argument("--by", default="system", help="ai ghi event (agent id, hook…)")
    sp.set_defaults(func=cmd_emit)

    sp = sub.add_parser("ask", help="hỏi giám đốc và chờ câu trả lời")
    common(sp)
    sp.add_argument("--ticket", required=True)
    sp.add_argument("--agent", required=True)
    sp.add_argument("--topic", required=True,
                    help="khóa điểm nhập nhằng; cùng topic thì dùng lại quyết định cũ")
    sp.add_argument("--location", required=True, help="file:line")
    sp.add_argument("--issue", required=True)
    sp.add_argument("-o", "--option", action="append", required=True)
    sp.add_argument("--suggested", type=int, default=0, help="index phương án đề xuất")
    sp.add_argument("--snippet")
    sp.add_argument("--snippet-file")
    sp.add_argument("--stage")
    sp.add_argument("--blocking", action="store_true")
    sp.add_argument("--id", help="id câu hỏi (mặc định sinh ngẫu nhiên)")
    sp.add_argument("--timeout", type=float, help="giây; hết giờ thì thoát mã 2")
    sp.add_argument("--no-wait", action="store_true", help="chỉ ghi câu hỏi, in id rồi thoát")
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("answer", help="giám đốc trả lời câu hỏi (không qua UI)")
    common(sp)
    sp.add_argument("question")
    sp.add_argument("text")
    sp.set_defaults(func=cmd_answer)

    sp = sub.add_parser("launch", help="mở phiên Claude Code dưới danh nghĩa một nhân viên",
                        epilog="đối số thêm cho claude đặt sau --, vd: -- --model sonnet")
    common(sp)
    sp.add_argument("agent", help="id nhân viên (xem `agents-office roster`)")
    sp.add_argument("--office", metavar="KEY",
                    help="office trong tòa nhà: tự lấy event log, đội hình và thư mục của nó")
    sp.add_argument("--building", metavar="TOML", help="file tòa nhà")
    sp.add_argument("--ticket", help="ticket đang làm; bỏ trống thì tạo ticket theo phiên")
    sp.add_argument("--roster", metavar="TOML", help="file đội hình")
    sp.add_argument("--cwd", help="thư mục làm việc (vd worktree của ticket)")
    sp.add_argument("-p", "--print", metavar="PROMPT",
                    help="chạy không tương tác với prompt này (claude --print)")
    sp.add_argument("--claude", default="claude", help="lệnh claude")
    sp.add_argument("--dry-run", action="store_true", help="chỉ in lệnh sẽ chạy")
    sp.set_defaults(func=cmd_launch)

    sp = sub.add_parser("ticket", help="giao việc (tạo ticket) không qua UI")
    common(sp)
    sp.add_argument("title")
    sp.add_argument("-d", "--description", help="mô tả yêu cầu")
    sp.add_argument("--auto", action="store_true", help="để bộ điều phối tự chạy ticket")
    sp.add_argument("--scope", action="append", choices=["be", "fe"],
                    help="phạm vi (workflow chia BE/FE)")
    sp.add_argument("--office", metavar="KEY", help="office trong tòa nhà")
    sp.add_argument("--building", metavar="TOML", help="file tòa nhà")
    sp.add_argument("--roster", metavar="TOML", help="file đội hình")
    sp.set_defaults(func=cmd_ticket)

    sp = sub.add_parser("dispatch", help="chạy bộ điều phối không cần TUI")
    sp.add_argument("--office", metavar="KEY", help="chỉ office này (mặc định: mọi office)")
    sp.add_argument("--building", metavar="TOML", help="file tòa nhà")
    sp.add_argument("--once", action="store_true", help="chạy một nhịp rồi thoát")
    sp.add_argument("--interval", type=float, default=2.0, help="giây giữa hai nhịp")
    sp.set_defaults(func=cmd_dispatch)

    sp = sub.add_parser("building", help="quản lý các office (tầng) trong tòa nhà")
    sp.add_argument("--building", metavar="TOML", help="file tòa nhà")
    bsub = sp.add_subparsers(dest="action")
    sp.set_defaults(func=cmd_building, action="list")
    bsub.add_parser("list", help="liệt kê các tầng")
    add = bsub.add_parser("add", help="thêm một office (bộ service) thành tầng mới trên cùng")
    add.add_argument("path", nargs="?", default=".", help="thư mục gốc của bộ service")
    add.add_argument("--key", help="định danh ngắn (mặc định: tên thư mục)")
    add.add_argument("--name", help="tên phòng (mặc định: tên thư mục)")
    add.add_argument("--project", help="phòng này làm dự án gì (hiện trên tầng)")
    add.add_argument("--events", dest="office_events", metavar="PATH",
                     help="event log (mặc định <path>/.office/events.jsonl)")
    add.add_argument("--roster", dest="office_roster", metavar="TOML",
                     help="đội hình (mặc định <path>/.office/roster.toml nếu có)")
    rm = bsub.add_parser("remove", help="bỏ một office khỏi tòa nhà")
    rm.add_argument("key")

    sp = sub.add_parser("roster", help="xem đội hình hiện tại, hoặc tạo file mẫu")
    sp.add_argument("--roster", metavar="TOML", help="file đội hình cần xem")
    sp.add_argument("--init", nargs="?", const="", default=None, metavar="PATH",
                    help=f"tạo file đội hình mẫu (mặc định {DEFAULT_ROSTER_PATH})")
    sp.add_argument("--force", action="store_true", help="ghi đè khi --init")
    sp.set_defaults(func=cmd_roster)

    sp = sub.add_parser("hook", help="(Claude Code gọi) đọc JSON hook từ stdin, ghi trạng thái")
    sp.set_defaults(func=cmd_hook)

    sp = sub.add_parser("statusline", help="(Claude Code gọi) đọc JSON statusLine từ stdin, "
                        "ghi usage 5h/tuần cho panel, in một dòng trạng thái")
    sp.set_defaults(func=cmd_statusline)

    sp = sub.add_parser("usage", help="xem usage 5h/tuần đã ghi, hoặc gắn statusLine toàn cục")
    sp.add_argument("--install-statusline", action="store_true",
                    help="gắn `agents-office statusline` vào ~/.claude/settings.json "
                         "(phiên Claude interactive nào cũng ghi usage)")
    sp.add_argument("--force", action="store_true",
                    help="thay statusLine đang có bằng agents-office")
    sp.set_defaults(func=cmd_usage)

    sp = sub.add_parser("metrics", help="số liệu hiệu quả từng phiên, theo office và toàn tòa nhà")
    sp.add_argument("--office", help="chỉ một office (key trong tòa nhà)")
    sp.add_argument("--by", choices=("office", "agent", "stage", "ticket", "day", "session"),
                    default="agent", help="nhóm trong mỗi office (mặc định: agent)")
    sp.add_argument("--days", type=int, help="chỉ phiên bắt đầu trong N ngày gần nhất")
    sp.add_argument("--json", action="store_true", help="xuất JSON")
    sp.set_defaults(func=cmd_metrics)

    sp = sub.add_parser("mcp", help="(Claude Code gọi) chạy MCP server office qua stdio")
    sp.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["run-agent"]:  # nội bộ: bộ điều phối bọc phiên claude để lấy mã thoát
        from agents_office.dispatch import run_agent
        return run_agent(argv[1:])
    claude_args: list[str] = []
    if argv[:1] == ["launch"] and "--" in argv:  # phần sau -- chuyển nguyên cho claude
        i = argv.index("--")
        argv, claude_args = argv[:i], argv[i + 1:]
    args = build_parser().parse_args(argv)
    args.claude_args = claude_args
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
