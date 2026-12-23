# ECCO-obs-processing

Maps observational datasets onto ECCO model Grids on a fixed daily or monthly time axis and
exports annual netCDF and llc binary files. It replaces ECCO-obs-pipeline. The design is in
[docs/pipeline-redesign.md](docs/pipeline-redesign.md), the build order in
[docs/plans/](docs/plans/README.md), and the vocabulary in
[.claude/CONTEXT.md](.claude/CONTEXT.md).

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pre-commit install
cp ecco-obs.example.toml ecco-obs.toml   # then set its paths
uv run ecco-obs db upgrade
uv run ecco-obs status
```

Settings come from `ecco-obs.toml` in the working directory, or the file named by
`--config` or `ECCO_OBS_CONFIG`. Any setting can be overridden by an `ECCO_OBS_` environment
variable; the example file documents each one.

## Checks

CI runs these on every PR:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

A test's directory (`tests/unit/`, `tests/integration/`, `tests/live/`) sets its marker. Live
tests hit real providers, are skipped by default, and run weekly in CI; run them locally with
`uv run pytest -m live --no-cov`.

Build workers are spawned processes, so code a test runs in a worker lives in importable
modules (`tests/fakes.py`), not in the test file. Coverage collects each worker's data in
`.coverage-data/` and merges it at the end of the run.
