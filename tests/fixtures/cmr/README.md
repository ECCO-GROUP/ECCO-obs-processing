# CMR recordings

Real CMR search responses, replayed by the CMR adapter's tests with `respx`. No test contacts
CMR; `tests/live/` checks weekly that these still look like what CMR sends.

Recorded by `scripts/record_cmr_fixtures.py`, which lists the collections and windows. Each
directory is one collection:

- `collection.json`: the collection lookup by concept id.
- `<start>_<end>/page-<n>.json`: every Granule search page for those days, in order. Each file
  holds the request (parameters and `CMR-Search-After`) and the response (status, the
  `CMR-Hits`, `CMR-Search-After`, and content-type headers, and the UMM-G body).

A file whose name contains `edited` is a hand-edited copy of a recording, made to show an error
CMR cannot be made to produce on demand (a truncated page, a 5xx, a revision bump). Every other
file is exactly as recorded; never edit one to make a test pass.

## Re-recording

The script refuses to overwrite. To record a collection again, delete its directory and run:

```bash
uv run python scripts/record_cmr_fixtures.py <name>
```

The recent windows end on the day of recording, so a re-recorded collection gives different
Granules; tests that read a recent window must not assume which.
