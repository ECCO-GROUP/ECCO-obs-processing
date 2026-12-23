# 01 Model and state

Goal: the planner, database, and apply loop, proven against fake Granules and a fake build task.
No network, no real data, no regridding.

Decisions this implements: ADR 0001 (fingerprints), ADR 0002 (SQLite event log), one task per
(Dataset, Step) in its own process with the parent as the only database writer.

Done when the Guarantees from the design that don't need real data each have a passing test:

- A Record marked built always points to a complete chunk whose fingerprint matches.
- A config change that doesn't affect a stage's numbers doesn't change that stage's fingerprints.
- A run killed at any point, then rerun, ends in the same state as a run that was never killed.

Delivered as three PRs: 01a (steps 1 to 3), 01b (step 4), 01c (steps 5 to 9).

## Steps

1. **Domain types.** Frozen dataclasses in `ecco_obs/model.py`: `Granule`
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
   `run`; Alembic initialised with the first migration. One module, `ecco_obs/state.py`, exposes
   plain functions (`granule_listed`, `record_built`, `record_failed`, `records`, `events_for`);
   nothing else imports SQLAlchemy. Stale Records are the planner's job (step 5), since only it
   knows the expected fingerprints. `export` enters with 04 and worker heartbeats with 08, each
   as its own migration.
   Test first: migrating an empty file to head and back down; each function against a temp DB;
   replaying the event log from empty reproduces the current-state tables (hypothesis over
   random event sequences).

5. **Planner.** `plan(specs, catalog, state) -> Plan`: for every (Dataset, Step, Grid), the
   expected fingerprint, the recorded one, and their `diff`. A Plan prints and serialises.
   Test first (hypothesis over generated catalogs and states): a plan applied then replanned is
   empty; no Record whose fingerprint matches is ever planned; a revised Granule plans exactly
   the Records whose Step inputs include it, on every Grid.

6. **Run-size hold.** The hold guards against a fingerprint bug turning a routine run into a full
   reprocess, so it counts only rebuilds (Records whose recorded fingerprint no longer matches),
   not first builds. A plan over a threshold (rebuilds per Dataset, or share of a Dataset's
   Records; settings, placeholder defaults 500 and 10%) is saved, reported, and not applied
   unattended. A hold covers only the Datasets over a threshold; the rest of the run goes ahead.
   Applying a saved plan replans and refuses if the held Datasets' rebuilds differ from the saved
   ones; first builds listed since the hold go ahead, since they were never what was held. The
   `apply --plan <id>` flag arrives with the CLI wiring in 05.
   Test first: threshold boundaries, first builds never held, that a held plan leaves state
   untouched, and that an approval survives new first builds but not changed rebuilds.

7. **Apply loop.** Lock file with PID and run ID; one task per (Dataset, Step), each in its own
   `multiprocessing` process (`spawn` start method), at most N at once. The parent waits on the
   result pipes and kills any process past its deadline, so a hang or `SIGKILL` costs one task,
   not the pool. Workers write chunks via temp file and rename and return results; the parent
   records events only after the rename. Failure classes (provider, data, code). Retry and
   quarantine are keyed by (Dataset, Step): no retry within a run; a failed task is retried on
   the next run; quarantined after N consecutive failures; a fingerprint change clears the
   quarantine. There is no backoff between runs, because at a weekly cadence any delay shorter
   than a week does nothing. A Dataset is stopped for the rest of the run when at least 20
   tasks were attempted and half or more failed, recorded as a `stopped` event. The build task is
   an injected function; tests use a fake that writes a small array.
   Test first: two concurrent runs, one refused; a task that raises each failure class; a task
   that hangs is timed out and recorded failed; a task killed by `SIGKILL` is recorded failed and
   its siblings still finish.

8. **Crash tests.** A harness that runs apply in a subprocess and kills it and its workers with
   `SIGKILL` at each named checkpoint (before rename, after rename, before event, after event),
   on a Record in the middle of the batch, from an empty database and from a rebuild; reruns,
   and compares DB and store with a clean run. The rebuild case needs a `started` event before
   the chunk is replaced (ADR 0006).

9. **CLI.** `ecco-obs db upgrade` and `ecco-obs status` (plain text, no watch mode yet), against a
   DB path from settings. Settings via pydantic-settings and an example file. `plan` and `apply`
   get CLI wiring in 05, when there is a real catalog and spec to read.

## Out of scope

Real adapters (02), real mapping (03), the Zarr store (04; tests use a directory of `.npy`
chunks behind the same write interface), monitoring beyond `status`, worker heartbeats (08).
