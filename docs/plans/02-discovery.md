# 02 Discovery

Goal: real Granule records from NASA CMR feeding the planner, with downloads on demand. CMR is
the only real adapter; THREDDS and HTML adapters arrive with the first Dataset that needs them
(06). The interface and discovery stage are built for the weakest provider, which lists only a
URL, a modified time, and perhaps a size, and are tested against a fake one.

Decisions this implements: ADR 0007 (revisions are content checksums, probed when not
published; identity is the provider's stable name).

Done when: recorded CMR responses for AVHRR OI v2.1, run through discovery and the planner with
a test spec, give the Steps a scientist names for them; the live check passes on a developer's
machine; and these Guarantees pass:

- An incomplete provider listing never causes a withdrawal.
- A metadata-only change to a provider record does not change a Granule's revision.
- A file moved or renamed without a change of content rebuilds nothing.

The `plan` and `apply` commands stay in 05, as 01 set out.

## Steps

1. **Listing types.** `Adapter.list(collection) -> Listing`, where a `Listing` is either
   complete (every entry) or incomplete (a reason); there is no partial success. An entry has an
   id and URL, and optionally a modified time, size, checksum, and coverage; the CMR adapter
   also leaves out what a record lacks. The id is the provider's stable name (`GranuleUR`, or the
   basename for scraped listings). Revision trust is set per entry: `provider_revision` with a
   published checksum, `modified_time` when only a modified time or size can show a change;
   `none` waits for a Dataset that needs it.
   Test first: two entries with one id make the listing incomplete.

2. **Discovery stage.** Lists each collection once, however many specs read it, then compares
   each complete listing with the Granule table and writes `seen`, `revised`, `moved`, and
   `withdrawn` events. An incomplete listing writes one event per Dataset that reads the
   collection, with the collection and reason in its detail, and those Datasets are left out of
   the plan. The planner stays pure. Records built from a withdrawn Granule are not flagged in
   the database; `status` finds them from their fingerprints.
   Migration 0002 adds the listing's name, modified time, and size to `granule`; the name is
   the Granule's id until a move is recorded. Discovery takes the probe as a function, so moves
   and probe failures are decided here and step 5 supplies the real probe.
   Test first, with a fake weak adapter and fake probe: an incomplete listing plans nothing for
   its Datasets and records one event each; a complete listing missing a known Granule
   withdraws it and `status` reports its Records; two specs on one collection make one `list`
   call; the move, rename, and failed-probe cases listed under step 5.

3. **Withdrawal guard.** A complete listing that would withdraw more than a share of a
   collection's Granules (`max_withdrawal_share`, placeholder default 5%) is treated as
   incomplete and reported, before anything is probed, since a changed page layout or a mass
   rename looks the same. Names that a probe would show to be moves still count, so a mass
   rename is held rather than downloaded.
   Approval arrives with the CLI in 05.
   Test first: threshold boundaries; a guarded listing withdraws and downloads nothing.

4. **Downloads.** httpx with Earthdata credentials from `.netrc`. Redirects are followed by
   hand so a login goes only to its own host and only over HTTPS; the data host's session
   cookie is kept for the run. Timeouts, streaming to a temp file, checksum and size
   verification where published, rename into a cache directory keyed by Granule identity and
   revision. Files stay cached until built; eviction is out of scope. Settings: `cache_dir`
   (default `cache` beside the settings file), `download_timeout`.
   Test first: checksum or size mismatch is a data failure; timeout, error statuses, and a
   connection dropped mid-file are provider failures; a refused login names `.netrc`; a
   second request for the same revision is served from cache.

5. **Probe.** A new entry without a checksum or coverage, or a known one whose modified time or
   size changed, is downloaded, checksummed, and dated from the file's own metadata (ACDD
   `time_coverage_start` and `time_coverage_end`, else the time variable and its bounds). The
   checksum is the revision. A probe that fails records a failed event for that Granule, which
   is not planned (or keeps its known revision) and is probed again next run. Moves the netCDF
   reader to a runtime dependency.
   Covered in step 2 against a fake probe: a re-stamped file with unchanged content is not
   revised; a file moved to another directory records `seen` with its new URL and plans
   nothing; a renamed file with a matching checksum records `moved` and plans nothing; a
   renamed file with new content is a withdrawal and a new Granule.
   A time variable without bounds gives an instant (start equals end); how a spec turns an
   instant into a Step is the spec's, and step 8 notes which Datasets do this. Model
   calendars (`noleap`, `360_day`) are refused as data failures, since their dates are not
   real days. The probe is given the Granule's identity, which after a move is not the
   listing entry's name, so the download is cached where the build will look for it.
   Test first here: the probe's checksum and coverage for real netCDF files; a file with no
   readable time, an unreadable time, a model calendar, or a file that is not netCDF (a login
   page, say) is a data failure.

6. **Record CMR responses.** A script (not a test, run by the author) that fetches UMM-G JSON
   for a handful of AVHRR v2.1 and NASA_SSH_REF_SIMPLE_GRID_V11 days and writes them to
   `tests/fixtures/cmr/` with secrets stripped, refusing to overwrite. Error cases (truncated
   page, 5xx, revision bump) are hand-edited copies, named as such. Tests replay them with
   `respx`; no test touches the network.
   `scripts/record_cmr_fixtures.py` records each collection's lookup and every Granule search
   page, with the request and only the `CMR-Hits`, `CMR-Search-After`, and content-type
   headers; no login is sent, since CMR search is public. `tests/fixtures/cmr/README.md` points
   back to the script. A fixed past window gives stable fixtures, and
   AVHRR's is paged two at a time so it crosses a page boundary; a recent window shows Granules
   that may still be preliminary. G02202 is not in CMR (NOAA@NSIDC serves it), so it waits for
   the HTML adapter in 06. A recording is staged and renamed into place, so a failure leaves
   nothing. The error copies are made in step 7, from these.

7. **CMR adapter.** Search-after paging; `GranuleUR`; checksum from UMM-G
   `ArchiveAndDistributionInformation`; temporal extent; the data URL; `revision-date` as the
   modified time. Complete means every page succeeded and the entries collected equal
   `CMR-Hits`.
   Test first, against recordings: paging across a boundary; a truncated page (incomplete); a
   5xx mid-listing (incomplete, classed provider); a `revision-id` bump with unchanged checksum
   (no new revision); a changed checksum (new revision); a record with no checksum or no
   temporal extent (left for the probe).
   The data URL is the one HTTPS `GET DATA` link; none or several is a data failure. Checksum
   and size come from the `ArchiveAndDistributionInformation` entry named like that URL, since
   a record also lists sidecars such as its `.md5`. An open-ended range is left for the probe; a
   `SingleDateTime` is an instant. An incomplete listing carries a failure class: provider when
   CMR did not answer in full (an error status, a short or overlong count, `CMR-Hits` changing
   between pages), data when a record cannot be used. Error cases are edited from copies in the
   test, not saved as files, so each edit sits beside the assertion it serves.

8. **Granule dates.** Coverage comes from UMM-G `TemporalExtent` or the probe, never the
   filename. Note what each recorded Granule reports (instant or range, how the producer stamps
   a day, whether preliminary and final files share a day); 04 depends on it.
   Test first: each recorded fixture maps to the Step a scientist names for it.

9. **Live check.** `tests/live/test_cmr.py`, marked `live`: lists one recent week of each
   configured CMR collection and asserts the response still parses. The live workflow stops
   tolerating an empty run.

10. **Findings note.** `docs/plans/02-findings.md`: per collection, CMR or not, which of
    checksum, coverage, modified time, and size the listing gives, revision behaviour, and how
    often the probe would run. 04 is revised against it.

## Out of scope

THREDDS and HTML adapters, the `plan` and `apply` commands, selection policies beyond `all`,
interim handling, Roles, cache eviction, re-probing for `none` trust.
