# 01 Model and state

Goal: the planner, database, and apply loop, proven against fake Granules and a fake build task.
No network, no real data, no regridding.

Decisions this implements: ADR 0001 (fingerprints), ADR 0002 (SQLite event log), one task per
(Dataset, Step) on a process pool with the parent as the only database writer.

Done when the Guarantees from the design that don't need real data each have a passing test:

- A Record marked built always points to a complete chunk whose fingerprint matches.
- A config change that doesn't affect a stage's numbers doesn't change that stage's fingerprints.
- A run killed at any point, then rerun, ends in the same state as a run that was never killed.

## Steps

1. **Domain types.** Frozen dataclasses or pydantic models in `ecco_obs/model.py`: `Granule`
   (provider, collection, id, revision, revision trust, coverage, url, checksum), `Step` (a day
   or month with UTC bounds and a center), `Selector`, `Role`, `StepInputsEntry`, `StepInputs`.
   Test first: Step arithmetic (leap years, month bounds, midpoint of February), equality and
   hashing of StepInputs independent of entry order.

2. **Fingerprints.** `Fingerprint` with named components, a stable canonical serialisation
   (sorted keys, no floats in identity fields), and a `diff(old, new) -> list[component]`.
   Test first (hypothesis): permuting dict keys or StepInputs entries never changes the hash;
   changing any single component always does, and `diff` names exactly that component.

3. **Spec field marks.** A pydantic base whose fields must carry `numeric` or `descriptive` in
   `json_schema_extra`; a helper that returns the numeric projection of a spec.
   Test first: a model with an unmarked field fails a registry test; changing a descriptive field
   leaves the numeric projection identical.

4. **Database schema and migrations.** SQLAlchemy Core tables `event`, `granule`, `record`,
   `export`, `run`, `worker_heartbeat`; Alembic initialised with the first migration. One module,
   `ecco_obs/state.py`, exposes plain functions (`record_built`, `record_failed`,
   `stale_records`, `events_for`); nothing else imports SQLAlchemy.
   Test first: migrating an empty file to head and back down; each function against a temp DB;
   replaying the event log from empty reproduces the current-state tables (hypothesis over
   random event sequences).

5. **Planner.** `plan(specs, catalog, state) -> Plan`: for every (Dataset, Step, Grid), the
   fingerprint it should have against the one recorded, and the reason (`diff`). Plans are
   values that print and serialise.
   Test first (hypothesis over generated catalogs and states): a plan applied then replanned is
   empty; no Record whose fingerprint matches is ever planned; a revised Granule plans exactly
   the Records whose Step inputs include it, on every Grid.

6. **Run-size hold.** A plan over a configured threshold (per Dataset count or share of store)
   is saved, reported, and not applied unattended; `apply --plan <id>` applies it by hand.
   Test first: threshold boundaries, and that a held plan leaves state untouched.

7. **Apply loop.** Lock file with PID and run ID; tasks grouped by (Dataset, Step); a
   `ProcessPoolExecutor` with per-task timeout; workers write chunks via temp file and rename and
   return results; the parent records events only after the rename. Failure classes (provider,
   data, code), retry with backoff, quarantine after N failures, Dataset stop when a failure share
   is exceeded in one run. The build task is an injected function; tests use a fake that writes a
   small array.
   Test first: two concurrent runs, one refused; a task that raises each failure class; a task
   that hangs is timed out and recorded failed; a task killed by `SIGKILL` is recorded failed.

8. **Crash tests.** A harness that kills apply at each recorded checkpoint (before rename, after
   rename before event, mid-batch), reruns, and compares DB and store with a clean run.

9. **CLI.** `ecco-obs plan`, `ecco-obs apply`, `ecco-obs status` (plain text, no watch mode
   yet), against a DB path from settings. Settings via pydantic-settings and an example file.

## Out of scope

Real adapters (02), real mapping (03), the Zarr store (04; tests use a directory of `.npy`
chunks behind the same write interface), monitoring beyond `status`.
