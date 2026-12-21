# Implementation plans

The design is in `docs/pipeline-redesign.md`. Each plan is one milestone that ends in something
that runs and is tested. Each step names the tests it adds first, then the code that passes them.

## Milestones

0. Skeleton: package layout, tooling, CI, CONTEXT.md, carried-over ADRs, Grids and golden fixture.
1. Model and state: core types, SQLite event log, fingerprints, plan/apply. Fake adapters and builds.
2. Discovery: adapter interface, CMR adapter, recorded-response tests, complete-listing rule.
3. Grids and weights: flat-cell Grid, sparse footprint weights keyed by source-grid hash, binning.
4. Store and export: Zarr store on the fixed time axis, monthly means, annual netCDF and binary.
5. First Dataset end to end: spec schema, Field processing, reference-output test.
6. Remaining pilot ports: G02202, NASA-SSH along-track, GRACE-FO mascons or ATL21 daily.
7. Shadow running and the per-Dataset comparison report.
8. Monitoring, dashboard, and operations.

00 to 03 are detailed, 04 and 05 are outlines, and 06 to 08 are stubs. Discovery comes before
Grids and store because real provider records (coverage, revisions, Selectors) shape the Record
and store design.

## Engineering baseline

- Installed package, `src/` layout, uv with a committed lockfile.
- Python 3.12. No `ecco-v4-py`; our llc binary writer is checked byte for byte against a legacy
  binary in 03.
- mypy strict, ruff, pytest with hypothesis, and a coverage gate, all in CI with a changelog
  check. Settings are in `pyproject.toml`.
- Commits are one line. Detail goes in the PR description.

## Scope rules

- A spec field, adapter option, or policy enters with the first ported Dataset that needs it,
  and with its test.
- Code versions live in the code they describe. Specs name plugins without versions.
- Roles may come from the filename when the provider offers nothing better. Dates never do.
