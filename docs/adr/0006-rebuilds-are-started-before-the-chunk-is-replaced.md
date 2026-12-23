# A rebuild records `started` before its worker can replace the chunk

The obvious rule for write-then-record is the one in the design: write to a temporary file,
rename it into place, then record the Record as built. That keeps a first build safe, but not a
rebuild. Before the rebuild the Record is already built at the old fingerprint. A run killed
between the rename and the new `built` event leaves the database saying built at the old
fingerprint while the store holds the new chunk, and the replan sees a fingerprint mismatch, so
nothing is lost. But in that window the Guarantee "a Record marked built always points to a
complete chunk whose fingerprint matches" is false, and a reader such as an export or the
weekly reconciliation would trust a chunk it should not.

So before starting a task, the apply process writes a `started` event for each of its Records
that is currently built. The Record's status becomes `building` and its `built` column keeps the
old fingerprint, so the store and the database never disagree about what was last built, but no
Record promises the chunk until the new `built` event. A killed run leaves those Records
`building`, and the next plan retries them.

First builds and retries of failed Records skip the event, since nothing marked built can be
contradicted. The crash tests kill a rebuild between rename and event and fail without it.
