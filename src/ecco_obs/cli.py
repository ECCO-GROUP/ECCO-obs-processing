import argparse
from collections.abc import Sequence
from importlib.metadata import version


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ecco-obs")
    parser.add_argument("--version", action="version", version=f"ecco-obs {version('ecco-obs')}")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """Run the ecco-obs command line; argv defaults to sys.argv[1:].

    Always exits via SystemExit: 0 for --version, 2 for a usage error.
    """
    parser = _build_parser()
    parser.parse_args(argv)
    # No subcommands exist yet, so reaching here means nothing was asked for.
    parser.error("a command is required")
