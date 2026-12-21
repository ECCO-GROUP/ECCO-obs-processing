# 02 Discovery

Goal: real Granule records from NASA CMR feeding the planner, with downloads on demand. CMR
only; THREDDS and HTML adapters arrive with the first Dataset that needs them (06).

Done when: `ecco-obs plan` lists the Steps AVHRR OI v2.1 would build, from recorded CMR
responses in tests and from live CMR on a developer's machine, and these Guarantees pass:

- An incomplete provider listing never causes a withdrawal.
- A metadata-only change to a CMR record does not change a Granule's revision.

## Steps

1. **Adapter interface.** `Adapter.list(collection) -> Listing`, where a `Listing` is either
   complete (with every Granule) or incomplete (with a reason); there is no partial success.
   Each adapter declares its revision trust (`provider_revision`, `modified_time`, `none`).
   Test first: the planner given an incomplete Listing makes no plan for that Dataset and records
   one event; given a complete Listing missing a known Granule, records it withdrawn and flags its
   Records without deleting them.

2. **Record CMR responses.** A small script (not a test) that fetches CMR UMM-G JSON for a
   handful of AVHRR v2.1 and G02202 days and writes them to `tests/fixtures/cmr/` with secrets
   stripped. Tests replay them with `respx` or `responses`; no test touches the network.

3. **CMR adapter.** Search-after paging, `revision-id` and `revision-date`, temporal extent,
   provider checksums from UMM-G `ArchiveAndDistributionInformation`, the data URL.
   Test first, against recordings: paging across a boundary, a truncated page (incomplete), a
   5xx mid-listing (incomplete, classed provider), a revision bump with unchanged checksum (no
   new revision), a changed checksum (new revision).

4. **Granule dates.** Coverage comes from UMM-G `TemporalExtent` only. Record what each
   recorded Granule actually reports, because the shape of these extents (instant, range, how
   the producer stamps a day) is input to the store design in 04.
   Test first: each recorded fixture maps to the Step a scientist names for it.

5. **Downloads.** Authenticated fetch with Earthdata credentials from `.netrc`, timeouts,
   streaming to a temp file, checksum verification where published, rename into a cache
   directory keyed by Granule id and revision. Cache eviction is out of scope.
   Test first: checksum mismatch is a data failure; timeout is a provider failure; a second
   request for the same revision is served from cache.

6. **Collection listed once.** A run lists each collection once however many Datasets read it.
   Test first: two specs on one collection, one recorded request.

7. **Live check.** `tests/live/test_cmr.py`, marked `live`: lists one recent week of each
   configured CMR collection and asserts the response still parses.

8. **Findings note.** A short `docs/plans/02-findings.md` on what real records looked like:
   extents, revision behaviour, checksum availability per provider. Plan 04 is revised against it
   before it starts.

## Out of scope

THREDDS and HTML adapters, selection policies beyond `all`, interim handling, roles.
