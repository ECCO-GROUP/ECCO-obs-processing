# 05 First Dataset end to end

Status: outline. Detailed after 04 is grilled.

Goal: one real Dataset from CMR to delivered Exports, with the spec schema, Field processing as
pure functions, declared units, hard quality checks, and the reference-output test in CI.

## Open question: which Dataset first

The redesign names AVHRR OI SST. The only golden fixture that exists is
NASA_SSH_REF_SIMPLE_GRID_V11 on llc90, also a daily gridded L4 product on CMR. Starting with it
means the reference-output test has an oracle on day one; starting with AVHRR means making a new
reference from the legacy pipeline first. Decide before this plan is detailed.

## Steps (provisional)

1. Spec schema with only the fields this Dataset needs, each marked numeric or descriptive.
2. Config translation script for this one legacy YAML; output reviewed by hand.
3. Field processing: pure functions with code-declared versions; declared source and target
   units; any failure fails the Record.
4. Hard checks: file opens, variables present, units match, not all-NaN.
5. Reference-output test: reference Granule through the whole path to netCDF and binary,
   compared with physical tolerances; fails when output moves without a version bump.
6. Comparison against the legacy Exports for the same period.
