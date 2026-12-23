# Changelog

Notable changes to ECCO-obs-processing. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

- `ecco-obs --version` installs and runs; no processing commands yet.
- Core types for Granules, Steps, and Step inputs; fingerprints that name the component that
  changed; spec fields must each be marked numeric or descriptive.
- A SQLite state database: an event log of Granule and Record changes, with current-state
  tables rebuilt from it.
- Planning and applying against fake Datasets: a run builds only Records whose fingerprint
  changed, holds a Dataset with a large rebuild for approval, and retries, quarantines, or stops
  a Dataset on failures. Not yet runnable on real data.
- `ecco-obs db upgrade` and `ecco-obs status`, reading settings from `ecco-obs.toml`.
  **Copy `ecco-obs.example.toml` to `ecco-obs.toml` and set its paths.**
- `ecco-obs status` lists Records built from a Granule the provider has since withdrawn.
  **Run `ecco-obs db upgrade`.**
- A provider listing that would withdraw more than `max_withdrawal_share` of a collection is
  held as incomplete; the default is 5%.
- Granules are downloaded to `cache_dir` with Earthdata logins from `~/.netrc`, verified
  against any published checksum and size. **Add your Earthdata login to `~/.netrc`.**
- A Granule whose listing gives no checksum or dates is downloaded and dated from its own
  netCDF metadata, never from its filename.
- NASA CMR collections are listed by concept id; a listing CMR does not return in full is held
  as incomplete.
