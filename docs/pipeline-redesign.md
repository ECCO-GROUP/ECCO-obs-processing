# Pipeline redesign: approach

Status: proposal, for discussion.

In short: rebuild the pipeline so that every output records what it was built from and the system
works out for itself what needs reprocessing, replace Solr with a small relational database, and
monitor both whether the pipeline is keeping up and whether its data looks physically right. The
outputs ECCO receives stay the same: annual files with daily records and monthly means, in the
same formats. The current pipeline keeps running until each Dataset has been ported and checked.
The decisions that need a scientist are collected under Questions to settle.

## Why change anything

The pipeline finds new and updated observations from several providers, maps them onto the Grids
ECCO uses, and assembles the results into annual netCDF and binary files. The current code does
this and works. The trouble is with what it knows about its own outputs.

Today each annual file gets a descendants JSON listing the Solr records it came from, but nothing
records which code, config, or provider revision produced it, and nothing checks whether it is still
current. That depends on someone having bumped `t_version` or `a_version` after changing code or
config, and on Solr's records matching what is on disk. When either slips, a stale file looks
exactly like a good one, and it reaches ECCO without any warning. These errors are the expensive kind, because they show
up months later as an unexplained feature in a model run, and finding the cause means reconstructing
history by hand.

The redesign aims at two properties:

- **Provenance:** for any output, we can say what it was built from, and the system can say on its
  own whether it is still current.
- **Monitoring:** at any time, we can see whether the pipeline is keeping up with the providers, and
  whether the data it produces looks physically right.

Everything else in this document is there to support those two.

## Why not Solr

Solr is a search engine. It is very good at full-text search, faceting, relevance ranking, and
fuzzy matching over millions of documents. We use none of those. What we actually ask of it is
bookkeeping:

- which provider files we have seen, and at what revision,
- which outputs exist for each Dataset, Field, and Grid, and what they were built from,
- which annual files need rebuilding because something upstream changed.

Those are relational questions with joins ("every output that depends on this file"), and they need
transactions so a crash halfway through a run doesn't leave the records half-written. Solr supports
neither well, so the pipeline code makes up for it with extra queries and checks.

It has also cost us whole reprocessing runs. When a Solr upgrade broke the schema, the existing
outputs were fine but nothing could be reused, so we reran everything. The only record of the
outputs lived in a service that could be upgraded out from under us.

The proposal replaces Solr with a small relational database: SQLite to start, Postgres if we ever
need several machines writing at once. The outputs also carry their own provenance, so losing or
migrating the database never again means a reprocess.

## Core model

### Three kinds of thing

- A **source file** is what a provider serves. It has an identity, a revision, a checksum where the
  provider publishes one, and a time coverage.
- A **Granule** is one Dataset's data for one time step: one day, or one month for a monthly
  Dataset (see Time axis below). It is defined as a list of (source file, selector) pairs, where the
  selector says which part of a file is meant: a group, a time index, a hemisphere. Usually a
  Granule is exactly one whole file, but not always: one file can hold many time steps, and one
  time step can need several files.
- An **output** is something the pipeline builds: one Field of one Granule on one Grid, or an
  export assembled from many of those.

The current pipeline treats a source file and a Granule as the same thing. Where they aren't, it
writes new files at harvest to force them to match. Separating them removes that whole category of
special-case code. Note that this changes the meaning of Granule from the current vocabulary, where
it means one harvested file.

### Time axis

ECCO needs annual files with one record per calendar day, plus monthly means. Every Dataset is
therefore either daily or monthly, as it is today, and each Granule is exactly one step on that
axis: one UTC calendar day, or one calendar month. Monthly Datasets are never expanded into daily
records.

- **Most sources already arrive as one file per step.** Where one doesn't, the Granule's selectors
  make it one, replacing the harvest-time slicing the current code does: a day inside a monthly
  file, a month inside a whole-record file. Transformation only ever sees one daily or one monthly
  step, as it does now.
- **A product averaged over a window** (the 5-day SSH grids, the 9- and 18-day SSS) is a daily
  Dataset like today, assigned to the day its source names, with the full averaging window
  recorded as the Granule's coverage so the provenance says what the value represents.
- **Each slot's time and bounds come from the axis,** not from per-Dataset code: noon and the day's
  bounds for a daily slot, the month's midpoint and bounds for a monthly one. The source file's own
  time and bounds are recorded and compared with the slot they were assigned to; a source whose
  bounds don't overlap its slot is flagged rather than silently relabelled.
- **The axis is complete.** Each year of the store has every day from 1 January to 31 December,
  allocated up front. Days that can't be filled stay as fill values, so every annual export has 365
  or 366 records without any assembly logic.
- **Missing and not-yet-built are different.** Each day carries a status: has data, no data exists
  (the provider has nothing for that day after selection), waiting, or failed. An export of a
  year with days still waiting or failed is marked provisional and rebuilt once they resolve, so a
  fill value in a delivered file always means the data doesn't exist, never that we missed it.
- **Waiting has a limit.** Each Dataset declares how long its provider normally takes to publish,
  plus a grace period. A day still waiting after that is recorded as no data, with that reason, so
  a gap the provider never fills doesn't keep a year provisional forever. If the file turns up
  later, it is built like any other new revision.
- **Monthly means are computed from the daily axis** by a declared rule: which days count, the
  minimum number of valid days, and how NaNs are treated. The rule is versioned, and the number of
  days behind each monthly value is recorded alongside it.

### Fingerprints

Each output has a fingerprint: a hash of everything that determines its contents. The pipeline
compares the fingerprint each output *should* have with the one it *has*, and rebuilds only those
that differ. The planning step reads only catalogs, configs, and the database, so it is cheap, and
it can print the plan before anything runs: "these 4,200 outputs will be rebuilt, because the wet
mask of this Grid changed."

What goes into a fingerprint decides whether this works, so it is scoped tightly per stage:

- **Inputs:** the revisions of the source files and the selectors that define the Granule, plus any
  other Dataset the output depends on.
- **Config:** only the config fields that affect that stage's numbers. A change to a Field's
  long name or a Dataset's reference text re-exports the files; it does not regrid anything.
- **Grid:** the hash of the target Grid's geometry and wet mask.
- **Code:** a declared version for each processing function and each stage's core, not the commit.
  If the commit were in the fingerprint, every commit would reprocess everything.

That last point means versions are still written by hand, but forgetting one is caught by a
reference-output test. A small set of reference inputs, at least one for each mechanism in the
appendix (gridded, hemispheric pair, along-track, grouped file, monthly), runs through the whole
path in CI, from source file to exported netCDF and binary. Each result is compared against its
stored reference with physical tolerances. If an output moves and no version was bumped, CI fails;
if a version was bumped, the reference is regenerated deliberately in the same pull request. If
nothing moves, nothing is asked, however much the code changed.

This replaces an earlier idea of pinning a hash of each function's code next to its version. A
prototype replayed that over the 20 commits since March 2024 that touched the transformation code.
It did catch the September 2024 bin-averaging bug, but it missed the endianness fix until the
export functions were added by hand. It cannot see library upgrades at all. And about one commit in
two moved a pin without changing any output. The reference-output test catches all three kinds of
change and doesn't raise false alarms on refactors. The repo's existing golden-file test is the
first of these references.

The same test covers library upgrades. The commit and the environment (lockfile hash, library
versions) are recorded with every output but are not part of the fingerprint. An upgrade that
moves a reference output gets a version bump like any other output change.

### State

The database records source files, Granules, outputs, and their fingerprints, as an append-only
log of events (seen, revised, withdrawn, built, failed, waiting, superseded) with a reason for each.
Current state is a view over that log. This is what makes "what did this output look like in March,
and why did it change?" answerable.

The outputs carry enough to rebuild the current state if the database is lost: each time slice in
the store records its fingerprint and provenance ID, and each exported file carries its provenance
in attributes or, for binary files, a JSON sidecar. The event history cannot be rebuilt from files,
so the database itself is backed up. It is small enough that a nightly copy is the whole solution.

### Running

A run is plan, then apply. Cron runs both. Only one run can hold the lock at a time. Each output is
written to a temporary location, moved into place, and only then recorded as built, so a crash
leaves at worst a rebuildable gap and never a record that points at a missing or partial file.

A plan above a set size (a number of outputs per Dataset, or a share of the store) is not applied
unattended. The run stops after planning and reports what it would have rebuilt and which part of
the fingerprint changed. A deliberate reprocess is approved by applying that plan by hand. Without
this, a fingerprint bug or an unexpected Grid hash change quietly turns a weekly run into a full
reprocess.

Each failure is classed as provider (timeouts, server errors, refused credentials), data (a file
that won't open or fails a hard check), or code (anything else). A Granule that fails is retried
on later runs with increasing delay, and after a set number of failures it is quarantined: it
shows in monitoring and stops being retried until someone clears it. Otherwise a permanently
broken file costs time on every run and fills the logs. When a large share of a Dataset's Granules
fail in one run, the Dataset is stopped instead, with one alert naming the failure class. A code
bug or a provider outage then raises one alert rather than quarantining hundreds of Granules one
by one.

Every network call, download, and worker has a timeout. A worker that is killed, by a timeout or
for running out of memory, is recorded as a failure, not left as a build that never finishes.

Because planning finishes before anything is built, a run knows its total amount of work from the
start. Each output is recorded as it finishes, and each worker updates a row every few seconds with
what it is working on (Granule, Grid, stage) and since when. Progress during a run is read from
those records. The database allows reads during a run without blocking it (SQLite in WAL mode), so
watching a run can't slow it down.

## Stages

### Discovery and download

Each run asks each provider what exists. One interface returns source-file records, with three
adapters behind it:

- **NASA CMR** (PO.DAAC, NSIDC cloud): a real catalog with revision IDs, temporal extents, and
  usually checksums. All of these get used; the current code only compares an update timestamp,
  so metadata-only changes trigger needless downloads.
- **THREDDS** (OSISAF): structured, with modification dates but no checksums.
- **HTML directory listings** (CATDS, NOAA@NSIDC): the weakest kind, scraped from a page layout
  that can change without warning.

Each adapter records how trustworthy its revision information is, and the weaker ones fall back to
checksumming after download. Before writing a new adapter, check whether the collection is now in
CMR; several have moved over the years.

A source file's dates come from its catalog record or its own metadata, never from a filename
pattern in a Dataset config. Filenames name the end of coverage, a processing time, or a cycle
number often enough that they can't be trusted as data dates.

A discovery result is only used if it is complete. A listing that fails partway stops planning for
that Dataset rather than being read as "these files are gone"; otherwise a provider outage looks
like a mass withdrawal. When a complete listing is missing a file we had, the file is recorded as
withdrawn and the outputs built from it are flagged, not deleted.

Each collection is listed once per run, however many Datasets read it. Files are downloaded when an
output needs building and can be deleted afterward. A local cache is an optimization, with one
exception: a Dataset whose provider has frozen or retired the collection gets its source files
archived once, because a code change would otherwise make its outputs stale and impossible to
rebuild. Monitoring watches for collections being retired so this happens in time.

### Selecting and assembling Granules

After discovery, each Dataset's spec turns source files into Granules:

- **Selection** chooses which files to use: skip interim products, or pick one file per period
  when the provider publishes several. This is a short list of named policies (for example "nearest
  to period start within N days") with a plugin for anything unusual, not a general rule language.
  The choice is recorded, and because it is re-evaluated every run, a late-arriving better match
  changes the selection and triggers a rebuild.
- **Interim products** get an explicit policy for each Dataset: skip them, or use them until the
  final product for that period appears and then supersede them automatically.
- **Assembly** maps files and selectors to periods, and declares what counts as a complete period:
  both hemispheres or either, every day of a month or some minimum. An incomplete Granule is
  waiting, not failed.

All of this is declared in the spec and validated when loaded. No code branches on a Dataset's
name. The appendix lists how each of today's unusual Datasets fits.

### Regridding

The current pipeline already computes its mapping once per source grid and target Grid and caches
it: a pyresample neighbour search that averages the source cells falling within each target cell's
footprint. The redesign keeps that idea and changes two things about it.

First, the mapping is stored as a sparse weight matrix (how much each source cell contributes to
each target cell), so applying it is one matrix multiply, and the mapping can be inspected and
tested on its own.

Second, the method becomes a per-Field choice. The current footprint average stays available and
is the default, so ported Datasets reproduce today's outputs. Conservative remapping, which keeps
area-integrated totals exact, becomes available where it suits a Field better, such as GRACE mass
or sea ice concentration near the coast. Switching a Field's method is a scientific decision taken
Dataset by Dataset after comparing results, not part of the port.

Today the source grid is not read from the file at all. It is rebuilt from `area_extent`, `dims`,
and `proj_info` in the Dataset config, and the cache key is the Grid name, hemisphere, and
`t_version`. In the redesign the source grid is read from each file's own coordinates and the
weights are keyed by a hash of it. If a provider changes its grid without announcing it, the key
changes, new weights are built, and the change shows up in provenance instead of producing quietly
wrong output. The three projection fields leave the config, along with `transpose`, which only
exists because the synthesized grid and the file's array order can disagree.

Along-track data has no fixed source grid, so it has no reusable weights. It goes through a
point-to-cell binning operator per Granule, behind the same interface.

The weights can be tested directly: a constant field must come out constant, and under
conservative remapping an integrated quantity must keep its global total. All Grids, llc included,
are described internally as a flat list of cells with centers, corners, and a wet mask. The llc
face layout only appears when writing binary files.

### Field processing

Each Field passes through three kinds of function today: preprocessing (opening a file, mostly to
pull variables out of a group), pre-transformation (masking and corrections on the source data),
and post-transformation (unit conversions and time fixes on the mapped data). The redesign keeps
the split but changes how the functions behave:

- **Preprocessing goes away.** Pulling a variable out of a group is a selector, so the two
  preprocessing functions in use (the NSIDC supplementary group, the ATL monthly group) become
  spec entries.
- **Functions are pure.** Each takes its input and returns a new value. Today they mutate the
  dataset in place and the same dataset is reused across Fields and Grids, which is why the
  NASA-SSH corrections need guard attributes to stop them from applying twice.
- **Masks belong to the Granule, not to each Field.** When several Fields need the same mask or
  correction, it runs once per Granule and every Field sees the result.
- **A failing function fails the output.** Today an exception inside a pre- or post-transformation
  is logged and swallowed, so a mask that errors leaves the data unmasked and a unit conversion
  that errors leaves the data in the wrong units, and both are recorded as successes. Only
  functions that raise one special error type currently stop the build. In the redesign any
  failure fails the output; a function that may legitimately do nothing says so by returning its
  input.
- **Unit conversions become declarations.** The common ones (kelvin to celsius, metres to
  centimetres, percent to fraction) are a declared source unit and target unit for the Field,
  checked by the quality checks, not functions that must be remembered.
- **Time is handled once, centrally.** Time bounds and center times are assigned by the time axis
  rules, not by per-Dataset functions (`MEaSUREs_fix_time`) or name checks in code (the
  `DEBIAS_LOCEAN` special case in today's `transform`).
- **Mapping failures are failures.** Today a failed mapping still writes an all-fill output file,
  which then has to be told apart from real output by an attribute. In the redesign a failure
  writes nothing to the store; the day's status records the failure and its reason.

### Hemispheres

Hemispheric Datasets are mapped one hemisphere at a time, and today the aggregation stage merges
the two by filling each one's NaNs from the other. Where both hemispheres have data for the same
target cell, the north value wins silently. In the redesign the merge is part of the Granule: both
hemispheres are mapped, combined by a declared rule, and cells where both have data are counted
in the quality record. On llc Grids they should never overlap, so a nonzero count is a check.

### Datasets that depend on other inputs

A Field that needs another input, such as a correction computed from an atmospheric record, simply
lists it as a dependency. The input's coverage and revision are part of the output's fingerprint.
An output whose input doesn't yet cover its period isn't buildable yet and is built on a later run.

### Store and export

Regridded Fields go into one chunked store (Zarr) per Dataset and Grid, on the fixed time axis
above: each day (or month) is a slot written in place and recorded with its fingerprint and status.
The exports are:

- the annual daily netCDF and binary files, one record per calendar day,
- the annual monthly-mean netCDF and binary files, computed from the daily axis,
- the annual monthly files for monthly Datasets.

Each export has its own fingerprint over the slots it contains, so a rebuilt day re-exports only its
year. Adding or changing an output format reruns only the exports.

The store is chunked one slot per chunk along time, so writing a day touches nothing else. Each
chunk is written to a temporary file and renamed into place, which keeps the write-then-record rule
from Running: a crash mid-write leaves the old chunk or the new one, never a mix.

## Datasets and configuration

Dataset specs stay declarative YAML, validated against a typed schema when loaded, so a malformed
spec fails immediately with a clear message. Anything the spec can't express goes in a small,
versioned Python plugin, and plugin versions are part of the fingerprint like any other code.

A provider's new version becomes a new Dataset. A continuous series is declared as a list of
Datasets with the period each covers, so retiring a version is an edit to that list, and the
fingerprints decide what is rebuilt.

Each Dataset states its time semantics: whether it is daily or monthly, whether its source
timestamps mark the start, center, or end of the period they cover, and its monthly-mean rule.

## Provenance

The questions the records must answer without anyone reconstructing history by hand:

- What was this output built from?
- What did a given change affect: a new revision, a config edit, a Grid mask update?
- Exactly which inputs did a given ECCO run use?
- When did this output last change, and why?

For each source file: provider, collection, file ID, revision, temporal coverage, URL, when it was
fetched, our checksum and the provider's where published, and the provider's metadata record as
received.

For each output: the fingerprint with each component stored separately, so a rebuild can say which
part changed; the Granule definition (files, selectors, and the selection decision); the resolved
config, stored in full; the commit, function versions, and environment; the Grid and weights
hashes; the run ID, host, and time; and its quality results and flags.

Two rules keep the record honest. Production runs refuse to start from uncommitted code or an
environment that doesn't match the lockfile, or the recorded commit means nothing. And when outputs
are delivered to an ECCO run or release, their fingerprints are frozen as a named snapshot and the
delivered files are kept. The model run cites the snapshot, and the pipeline can report what has
changed since. Keeping delivered outputs, rather than raw inputs, is what makes a delivery
reproducible after a provider stops serving the source.

## Monitoring

Two questions, monitored separately because they fail differently, both read from the same
database so the dashboard can't disagree with what is on disk.

### State: is the pipeline doing its job?

- **Coverage** against what the provider's catalog says exists, after selection, so a Granule we
  never picked up shows as a gap.
- **Latency:** how far each Dataset trails the provider, and each Grid's outputs trail discovery.
- **Status** for each Dataset and Grid: current, stale, waiting, failed, quarantined, with reasons.
- **Run health:** when the last run finished, how long stages took, planned versus done. An alert
  fires if no run completes in the expected window, because a stopped pipeline makes no errors.
- **Provider changes:** new collection versions, revisions, withdrawals, collections being retired.
- **Operations:** disk space, Earthdata credential expiry, provider errors and rate limiting.

### Quality: is the data any good?

- **On first sight of a source revision:** the file opens, expected variables, dimensions, and units
  are present, and fill fraction and value range are plausible. This is the cheapest place to catch
  a producer's format change.
- **On each output:** valid wet-cell fraction, range checks, and one or two physically meaningful
  global quantities per ECCO variable (global mean SSH, sea ice extent, global mean SST).
- **Across the record:** each summary series against its own history and seasonal cycle, and
  against other Datasets measuring the same quantity over the same period, including old and new
  versions of a Dataset during their overlap.

Hard checks (an all-NaN Field, wrong units, a missing variable) fail the build. Soft checks flag
the output, and the flag travels with it into provenance and exports. Thresholds are scientific
judgments, set by the science lead in versioned config. Changing a threshold re-evaluates flags
without rebuilding.

The reference-output test guards our code against changing outputs by accident. The quality records
catch what a fixed reference input can't, such as a change in the upstream data itself.

### Dashboard

Rebuilt on the database, with views for the current run's live progress, coverage and latency, the plan preview, lineage (for any
output, what built it; for any change, everything it affected), quality series with flags and
cross-Dataset comparisons, and run health with active alerts.

## Comparing inputs with ECCO model output

Comparing each Dataset with the ECCO state it constrains is a long-standing want, and it belongs in
a separate repository. It has different users, a different cadence (once per model run rather than
daily), and a dependency on model output that this pipeline never reads.

This pipeline gives it a stable interface: the per-Dataset, per-Grid store, already on model Grids;
snapshots, so a comparison uses exactly the inputs a run saw; provenance and quality flags; and
uncertainty Fields carried through regridding where a Dataset provides them, since a model-data
misfit only means something relative to the observation's error. The comparison tool reads these
and writes nothing back. Problems it finds come back here as bugs or new quality checks.

## Operating it

The pipeline runs weekly and unattended, maintained by two people, so it has to be clear when it is
working, loud when it isn't, and recoverable without anyone reconstructing state by hand.

### Guarantees

Everything above comes down to a short list of promises. Each one has a test that would fail if it
broke:

- A record marked built always points to a complete file whose fingerprint matches.
- An incomplete provider listing never causes a withdrawal.
- A fill value in a delivered file means the data doesn't exist, not that a build was missed.
- A config change that doesn't affect a stage's numbers doesn't change that stage's fingerprints.
- A code change that moves an output without a version bump fails CI.
- A run killed at any point, then rerun, ends in the same state as a run that was never killed.
- A delivered snapshot can be reproduced, or reported as changed, at any later time.

### Testing

- **Planner:** property-based tests over generated catalogs, configs, and database states, since a
  planning bug either reprocesses everything or silently misses outputs.
- **Crash tests:** kill a run at each stage, rerun it, and check that the database and store match
  a clean run.
- **Adapters:** integration tests against recorded responses from CMR, THREDDS, and each scraped
  page, including truncated and failing listings.
- **Providers:** a weekly live check that each adapter still parses each provider's current
  response, run separately from production, so a format change is caught before a production run
  depends on it.
- **Outputs:** the reference-output test described under Fingerprints.

### Visibility

- **Live progress.** A `status` command, with a watch mode, and a live dashboard view show the
  current run: its stage, outputs done against the planned total, failures and waits so far, build
  rate, and estimated finish, broken down by Dataset and Grid. They also show what each worker is
  doing and for how long, and the latest failures with links to their log lines. A worker whose row
  hasn't updated in a while is flagged as stalled. A run that holds the lock but completes nothing
  shows as a flat count, even when it logs no errors.
- **Run report.** Every run ends with a short report, whether it succeeded or not: what was built,
  what failed and why, what is waiting, what changed upstream, and anything quarantined or stopped.
  The report is how we find out how a run went, not the logs.
- **External heartbeat.** Each run checks in with a service off the pipeline's host when it
  finishes. That service alerts when no check-in arrives on time, which covers a dead host, a
  broken cron, and a run that hangs.
- **Reconciliation.** Once a week, a check walks the store and the exported files and compares them
  with the database: every recorded output exists with the recorded fingerprint, and every file on
  disk is recorded. Any mismatch is an alert. The records drifting away from what is on disk is the
  failure today's pipeline has with Solr, so it is checked for directly.
- **Logs.** Structured logs keyed by run, Dataset, Granule, and Grid, so the dashboard links each
  failure to its log lines.

### Recovery

- **Releases.** Production runs a tagged release, never a working tree. Rolling back means running
  the previous tag. Older code declares lower versions, so a rollback makes the outputs built by
  newer code stale. The planner shows that rebuild, and the run-size limit holds it for approval.
- **Database migrations.** Schema changes are numbered migrations, each tested against a copy of
  the production database before release.
- **Restore drills.** The nightly database backup is restored and checked on a schedule. We also
  measure how long rebuilding the whole store from providers takes, which decides whether the store
  needs its own backup.
- **Runbook.** One short entry per alert: what it means, what to check, and how to act on it, for
  example clearing a quarantine, forcing a rebuild, approving a held plan, or cutting a snapshot.
  The dashboard shows, without the runbook, whether a delivery is safe to take.

## Technology

Python throughout, plus SQL for the database. The heavy numerical work already runs in compiled
libraries (HDF5, NumPy, SciPy, ESMF) called from Python, and the rest is orchestration and file I/O.
Main libraries: xarray, netCDF4/h5netcdf, and zarr for data; pyresample for the current footprint
mapping and along-track binning, and ESMF through xESMF where conservative weights are wanted;
scipy.sparse to apply them; pydantic for spec validation;
a process pool, or Dask if we outgrow one machine. A compiled kernel is worth adding only if
profiling finds a hot loop NumPy can't handle.

## Validation and cutover

Outputs will differ from the current ones in small ways even with the same mapping method: mask
edges, fill values, float ordering in the averages. Byte-for-byte matching isn't the goal. Each Dataset is accepted once it
passes checks with physical tolerances: difference maps against current outputs, global means over
the full record, and spot checks against source data. Differences that turn out to be bugs in the
current pipeline are documented as corrections.

The new pipeline starts in its own repository, `ECCO-GROUP/ECCO-obs-processing`, rather than
inside this one, so production keeps its current code, lockfile, and CI untouched. Grids, the
golden fixture, CONTEXT.md, and the ADRs that still hold are copied over, and the Dataset configs
are translated by a script. Until it is archived, `ECCO-obs-pipeline` takes bug fixes only, and each
fix adds a reference input or an appendix row in the new repository.

1. Build the core: planner, database, discovery adapters, Grid description and weights, store, and
   exports.
2. Port four Datasets that each stress a different part of the model: a daily gridded L4 product
   (AVHRR OI SST), a hemispheric sea ice product (G02202), an along-track product (NASA-SSH), and
   a product with many periods in one file (the GRACE-FO mascons or ATL21 daily). If the core holds
   for these, the rest is mostly spec.
3. Run both pipelines side by side, with an automatic per-Dataset comparison report built from the
   same quality records the dashboard uses.
4. Port the remaining Datasets in batches, writing each one's quirks into its spec or a tested
   plugin. Switch ECCO's inputs over one Dataset at a time, once it has passed the comparison over
   several consecutive weekly shadow runs.
5. Retire the current pipeline at a natural break, such as an ECCO release.

## Risks

The long tail of Dataset quirks. The last few Datasets will take longer than the first many,
because each one's special handling has to be rediscovered from the current code. The appendix is
the start of that inventory; keeping it current while porting keeps the problem from coming back.

Fingerprint scope. Too broad and every change reprocesses everything, which people learn to work
around; too narrow and stale outputs slip through, which is the problem this design exists to
solve. The reference-output test is the safeguard, and it needs to be in place from the first
ported Dataset.

Gaps in the reference inputs. The reference-output test only sees what its inputs exercise, so a
change confined to an edge case (an overlapping hemisphere, a missing variable, a year boundary)
can pass unnoticed. Each Dataset that gets a plugin or special handling adds a small reference
input of its own when it is ported, the same way it adds a row to the appendix.

Running two systems at once. Keeping that period short depends on the comparison report being
automatic from the start.

## Questions to settle

Science:

- Which global quantities and tolerances define "passes" for each ECCO variable, and which quality
  checks are hard versus soft.
- For each Dataset with interim products: skip them, or use them until the final product appears.
- For each hemispheric or daily-composed Dataset: what counts as a complete period.
- For each windowed product (5-day SSH, 9- and 18-day SSS): whether the date the source names is
  the window's start, center, or end, and whether that is the day we want it on.
- The monthly-mean rule: minimum valid days, and whether it varies by ECCO variable.
- Whether the current selection rules (RDEFT4, GRACE) still reflect what we want.
- Which Fields, if any, should move from footprint averaging to conservative remapping after the
  port.
- Whether any current output has a known flaw to fix during the port rather than reproduce first.
- Which post-transformation functions are pure unit conversions that can become declarations, and
  which do something a declaration can't.
- Where hemispheres overlap on a target Grid: keep north, keep south, average, or treat any overlap
  as an error.

Operations:

- Which Grids and date ranges the new pipeline must cover first.
- How large a source-file cache is worth keeping. Without one, adding a Grid or changing a
  regridding method means downloading the full record again.
- How long to keep the outputs of superseded snapshots, and how snapshots tie into the ECCO release
  workflow.
- Where alerts go, and who responds to which kind.
- The run-size limit above which a plan waits for approval, and the failure share that stops a
  Dataset.
- Each Dataset's normal publishing delay and grace period before a waiting day becomes no data.
- Whether the dashboard moves to the new database in step 1 or after cutover.

## Appendix: current Datasets that test the model

Each unusual case in today's harvesting, and the mechanism that covers it.

| Case | Datasets today | Mechanism |
|---|---|---|
| Many periods in one file, one group per day | ATL20/ATL21 daily, cut from monthly files | Granule = (monthly file, `daily/dayNN` group) |
| Whole record in one file | GRACE-FO mascon | Granule = (record file, time index); a reissue makes every month stale at once |
| Data inside a group | G02202, G10016 supplementary fields; ATL monthly group | Selector names the group |
| Two files per period | Sea ice north/south (OSISAF, NSIDC, ATL) | Granule lists both; completeness rule |
| One collection, two Datasets | ATL daily and monthly; OSISAF daily and monthly | Collection listed once, two specs read it |
| Filename date is not the data date | RDEFT4 (end of coverage), ATL monthly (full timestamp, parsed to a day) | Dates from catalog coverage |
| One file chosen per period | RDEFT4 (month end, up to 2 days early); GRACE L3 (nearest month start, within 7 days) | Named selection policy, re-evaluated each run |
| Interim products | NRT (CMR), `icdrft` (OSISAF) | Interim policy per Dataset |
| Scraped catalogs | CATDS, NOAA@NSIDC | Weak-revision adapter with checksum fallback |
| Depends on another input | NASA-SSH along-track on an atmospheric pressure record | Declared dependency, part of fingerprint |
| No fixed source grid | NASA-SSH along-track | Binning operator, no cached weights |
| Averaged over a multi-day window | JPL 5-day SSH grids; CATDS 9- and 18-day SSS | Daily Dataset on the day its source names; window kept as coverage |
| Monthly product | AQUARIUS, SMAP, OISSS, GRACE, RDEFT4, monthly sea ice | Monthly axis; no daily expansion |
| Superseded producer version | AVHRR OI v2.0 before 2016, v2.1 after | Series of Datasets with periods; archive v2.0 source if retired |

And in today's transformation:

| Case | Datasets today | Mechanism |
|---|---|---|
| Preprocessing to reach a group | G02202/G10016 (`nsidc_seaice_nt_extraction`), ATL monthly | Selector names the group |
| Source grid built from config | Every gridded Dataset (`area_extent`, `dims`, `proj_info`, `transpose`) | Source grid read from the file and hashed |
| Time fixed by Dataset name | CATDS (`DEBIAS_LOCEAN` check in `transform`), MEaSUREs (`MEaSUREs_fix_time`) | Time axis rules and the Dataset's declared time semantics |
| Time bounds taken from the file | Datasets with `time_bounds_var` (OSI SAF daily, JPL 5-day SSH) | Slot bounds from the axis; source bounds recorded and checked |
| Unit conversion functions | `kelvin_to_celsius`, `meters_to_cm`, `seaice_concentration_to_fraction` | Declared source and target units |
| Corrections guarded against running twice | NASA-SSH IB and DAC (`_merra2_ib_applied`, `_dac_ibc_applied`) | Pure functions, applied once per Granule |
| Function errors swallowed | Every pre- and post-transformation except `PretransformationError` | Any failure fails the output |
| Failed mapping writes a placeholder | All Datasets (all-fill file plus a note attribute) | Nothing written; slot status records the failure |
| Hemispheres merged by NaN fill | Every hemispheric Dataset, at aggregation | Declared merge in the Granule; overlap counted |
