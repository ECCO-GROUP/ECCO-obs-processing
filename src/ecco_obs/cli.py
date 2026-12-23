import argparse
import sys
from collections.abc import Sequence
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path

from ecco_obs import settings, state
from ecco_obs.model import GranuleKey, RecordKey
from ecco_obs.state import RecordStatus


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ecco-obs")
    parser.add_argument("--version", action="version", version=f"ecco-obs {version('ecco-obs')}")
    parser.add_argument(
        "--config",
        type=Path,
        help="settings file (default: $ECCO_OBS_CONFIG, else ./ecco-obs.toml)",
    )
    commands = parser.add_subparsers(dest="command", metavar="command")
    db = commands.add_parser("db", help="manage the state database")
    db_commands = db.add_subparsers(dest="db_command", metavar="command", required=True)
    db_commands.add_parser(
        "upgrade", help="create the database or migrate it to the current schema"
    )
    commands.add_parser("status", help="the latest run and Record counts by Dataset and Grid")
    return parser


def _upgrade(cfg: settings.Settings) -> None:
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    state.upgrade(cfg.db_path)
    print(f"{cfg.db_path} is at the current migration")


def _describe_run(run: state.Run) -> str:
    started = f"{run.started_at:%Y-%m-%d %H:%MZ}"
    if run.finished_at is None:
        return f"Latest run {run.id}, started {started}, still running"
    took = timedelta(seconds=round((run.finished_at - run.started_at).total_seconds()))
    return f"Latest run {run.id}, started {started}, took {took}: {run.outcome}"


def _status(cfg: settings.Settings) -> None:
    db = state.connect(cfg.db_path)
    try:
        latest = state.runs(db, limit=1)
        counts = state.record_counts(db)
        lost = state.built_from_withdrawn(db)
    finally:
        db.close()
    print(_describe_run(latest[0]) if latest else "No runs yet.")
    if not counts:
        print("No Records yet.")
        return
    statuses = [s for s in RecordStatus if any(s in c for c in counts.values())]
    header = ["Dataset", "Grid", *(s.value for s in statuses)]
    rows = [
        [dataset, grid, *(str(c.get(s, 0)) for s in statuses)]
        for (dataset, grid), c in sorted(counts.items())
    ]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    print()
    for r in [header, *rows]:
        names = [r[i].ljust(widths[i]) for i in (0, 1)]
        numbers = [r[i].rjust(widths[i]) for i in range(2, len(r))]
        print("  ".join(names + numbers))
    if lost:
        print()
        print(_describe_withdrawn(lost))


def _describe_withdrawn(lost: dict[RecordKey, list[GranuleKey]]) -> str:
    n = len(lost)
    lines = [f"{n} Record{'' if n == 1 else 's'} built from a withdrawn Granule:"]
    for key, granules in sorted(lost.items()):
        ids = ", ".join(g.id for g in granules)
        lines.append(f"  {key.dataset} {key.grid} {key.step.first_day} ({ids})")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    """Run the ecco-obs command line; argv defaults to sys.argv[1:].

    Always exits via SystemExit: 0 on success, 1 when the command fails, 2 for a usage error.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.error("a command is required")
    try:
        cfg = settings.load(args.config)
        if args.command == "db":
            _upgrade(cfg)
        else:
            _status(cfg)
    except (FileNotFoundError, state.SchemaError) as exc:
        print(f"ecco-obs: {exc}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
