# 04 Store and export

Status: outline. To be grilled and revised against `02-findings.md` before starting.

Goal: Records written to a Zarr store per (Dataset, Grid) on the fixed time axis, and annual
Exports in the legacy formats built from it, each carrying provenance.

Done when: a year of fake Records exports to daily and monthly-mean netCDF and binary files that
open with the legacy readers ECCO uses, with 365 or 366 records, and these Guarantees pass:

- A fill value in a delivered file means the data doesn't exist, not that a build was missed.
- Rebuilding one day re-exports only that year.

## Open questions for the grilling

- Chunking: one Step per chunk along time, and per Field arrays or one array per Field group.
- Where Record status lives: only in the DB, or also as a per-chunk attribute in the store so the
  store can rebuild the DB.
- Exact export format compatibility: attribute names, fill value, time encoding, binary naming.
  Pin with a test against one current legacy Export before writing the exporter.
- Monthly-mean rule shape and where its version lives.
- Provisional Exports: how they are marked in the file.

## Steps (provisional)

1. Store layout and write-via-rename of one chunk, replacing the `.npy` stand-in from 01.
2. Axis allocation for a year; status per Record.
3. Monthly means from the daily axis with a versioned rule and day counts.
4. Export writers (netCDF, binary with JSON sidecar) and their fingerprints.
5. Reconciliation check: store and Exports against the DB.
