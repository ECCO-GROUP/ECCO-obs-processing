# Fingerprints use declared code versions, guarded by reference outputs

A Record's fingerprint is stored as separate components: inputs (each Step-inputs entry's
Granule, revision, Selector, and Role, plus the selection decision), dependencies, the spec
fields marked `numeric`, the target Grid hash, the source-grid hash, and the declared versions
of the mapping core and each processing function used. An Export's fingerprint covers its
Records' fingerprints, the spec fields marked `descriptive`, and the exporter version. Every
spec field must carry one of the two marks; a test fails on an unmarked field.

Code enters as hand-declared versions, not the commit or a hash of the function source. The
commit would rebuild everything on every commit. A prototype pinning source hashes against the
20 legacy commits since March 2024 that touched transformation code missed the endianness fix,
could not see library upgrades, and moved a pin without changing output in about half the
commits. Forgotten bumps are caught instead by the reference-output test: if an output moves
and no version changed, CI fails. The commit and environment are recorded with every output
but are not part of the fingerprint.

The source-grid hash is only known once a Granule is opened, so the plan assumes it unchanged
from the last build; a build that finds a different hash builds new weights and records which
component changed.
