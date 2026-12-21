# Implementation plans

The design these plans implement is `docs/pipeline-redesign.md` in ECCO-obs-pipeline (to be
copied here in milestone 0). Each plan is one milestone that ends in something that runs and is
tested. Steps inside a plan are test-first: each names the failing tests it adds, then the code
that makes them pass.

## Milestones

0. Skeleton: package layout, tooling, CI, CONTEXT.md, carried-over ADRs, Grids and golden fixture.
1. Model and state: core types, SQLite event log, fingerprints, plan/apply. Fake adapters and builds.
2. Discovery: adapter interface, CMR adapter, recorded-response tests, complete-listing rule.
3. Grids and weights: flat-cell Grid, sparse footprint weights keyed by source-grid hash, binning.
4. Store and export: Zarr store on the fixed time axis, monthly means, annual netCDF and binary.
5. First Dataset end to end: AVHRR OI SST, spec schema, Field processing, reference-output test.
6. Remaining pilot ports: G02202, NASA-SSH along-track, GRACE-FO mascons or ATL21 daily.
7. Shadow running and the per-Dataset comparison report.
8. Monitoring, dashboard, and operations.

Plans 00 to 03 are detailed. 04 and 05 are outlines with open questions, to be grilled once
discovery has shown what real Granule records look like. 06 to 08 are stubs.

Discovery comes before Grids and store because real provider records (coverage, revisions,
selectors into files) shape the slot and store design.

## Engineering baseline

- Installed package, `src/` layout, uv with a committed lockfile, a CLI entry point.
- Python 3.12. No `ecco-v4-py`; the llc binary writer is our own, checked byte for byte against
  a legacy binary early on. Revisit the dependency only if that fails.
- mypy `--strict` in CI from the first commit, with untyped third-party modules declared in one
  override block. pydantic mypy plugin.
- ruff starts from its defaults. Each additional rule family is added in its own step, argued for
  and agreed before it is enabled.
- pytest; hypothesis for planner and fingerprint properties; markers `unit`, `integration`,
  `live` (live never runs in PR CI); coverage gate on core packages.
- CI on every PR: lint, format check, types, tests, changelog check.
- Commits are concise one-liners. Detail goes in the PR description.

## Scope rules

- A spec field, adapter option, or policy enters the code with the first ported Dataset that
  needs it, and with its test. Nothing is built for a Dataset that hasn't been ported yet.
- Code versions live in the code they describe. Specs reference plugins by name only.
- Roles come from the filename where the provider offers nothing better; the ban on filename
  patterns applies to dates only.
