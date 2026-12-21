# Changelog

Notable changes to ECCO-obs-processing. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

- `ecco-obs --version` installs and runs; no processing commands yet.
- Core types for Granules, Steps, and Step inputs; fingerprints that name the component that
  changed; spec fields must each be marked numeric or descriptive.
- A SQLite state database: an event log of Granule and Record changes, with current-state
  tables rebuilt from it.
