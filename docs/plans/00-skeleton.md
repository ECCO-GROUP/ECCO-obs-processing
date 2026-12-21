# 00 Skeleton

Goal: an installable, empty package whose CI enforces the engineering baseline, with the design
documents, vocabulary, Grids, and golden fixture in place. Nothing pipeline-specific is built.

Done when: a PR to `main` runs lint, format check, mypy strict, and pytest, and fails on any of
them; `uv run ecco-obs --version` prints the package version.

## Steps

1. **Package and lockfile.** `pyproject.toml` with `requires-python = ">=3.12,<3.13"`, a `src/`
   layout (`src/ecco_obs/`), hatchling build backend, `uv.lock` committed. `ecco-obs` console
   script on a Typer or argparse CLI with only `--version`.
   Test first: `tests/test_cli.py` invokes the entry point and checks the version string matches
   `importlib.metadata.version("ecco-obs")`.

2. **Test layout.** `tests/unit/`, `tests/integration/`, `tests/live/`; markers `unit`,
   `integration`, `live` registered in `pyproject.toml` with `--strict-markers`; `live` deselected
   by default (`-m "not live"`). `pytest-cov` with a fail-under on `src/ecco_obs`, starting at
   the measured value and raised as code lands, target 90 on core packages.
   Test first: a deliberately unmarked test fails collection under `--strict-markers`.

3. **mypy strict.** `[tool.mypy] strict = true`, pydantic plugin, one `[[tool.mypy.overrides]]`
   block listing untyped third-party modules (`ignore_missing_imports`) and nothing else. No
   per-file ignores in `src/`.

4. **ruff, defaults only.** `ruff check` and `ruff format` with the default rule set. Pre-commit
   runs both on staged Python files, plus mypy.

5. **ruff rule families, one at a time.** Each family is proposed with what it catches in this
   codebase, agreed, then enabled in its own commit. Candidates, in proposed order: `I`
   (isort), `B` (bugbear), `UP` (pyupgrade), `SIM`, `PT` (pytest style), `ANN` (redundant with
   mypy strict, likely skipped), `D` (docstrings on public API), `DTZ` (naive datetimes; this
   pipeline is UTC throughout), `PTH` (pathlib), `RUF`. Rejected families are listed in
   `pyproject.toml` with a one-line reason so nobody re-proposes them.

6. **CI.** `.github/workflows/ci.yml`: `uv sync --locked`, `ruff check`, `ruff format --check`,
   `mypy`, `pytest`. A changelog check as in ECCO-obs-pipeline. A weekly `live.yml` stub that
   runs `pytest -m live` (empty for now).

7. **Documents.** Copy `pipeline-redesign.md` to `docs/`. `CHANGELOG.md` with an `[Unreleased]`
   section. `README.md`: what the repo is, `uv sync`, how to run checks. `.claude/CLAUDE.md`
   for this repo, adapted from ECCO-obs-pipeline's (Never list, prose rules, test rules), with
   the new layout and commands. Keep its git rule: no commits or other git writes; the author
   commits. Keep `.claude/skills/` in `.gitignore`.

8. **Carried-over ADRs.** Review ECCO-obs-pipeline ADRs 0001 to 0004. 0001 (parent owns I/O)
   is already absorbed into ADR 0002 here. 0002 (along-track nearest-cell binning), 0003 and
   0004 (MERRA2 IB and native store) are copied as new numbers with a line naming their origin,
   keeping only the parts that still hold. Superseded content is not copied.

9. **Fixtures.** Copy `grids/*.nc` (llc90, llc270, llc540, TPOSE, polar_stereo_n_25km) and
   ECCO-obs-pipeline's `tests/fixtures/golden_transformation/` as `tests/fixtures/golden/`,
   files unchanged. `.gitattributes` marks them binary; total is about 13 MB, under the
   threshold where Git LFS is worth its friction. A test asserts each Grid file opens and
   carries a `name` attribute.

## As built

- argparse, not Typer.
- A test's directory sets its marker; a test outside `unit/`, `integration/`, or `live/` fails
  collection.
- Coverage fail-under is 100, the measured value.
- The pydantic plugin and the mypy overrides block wait for the first dependency that needs
  them. netCDF4 is a dev dependency for the fixture test.
- The enabled and rejected ruff families are in `pyproject.toml`.
- Carried-over ADRs are 0003 to 0005.
- The polar stereographic Grid's `name` is `polar_stereo_n_25km_demo`, not its filename.

## Out of scope

Any pipeline code. Dataset configs (translated in 05).
