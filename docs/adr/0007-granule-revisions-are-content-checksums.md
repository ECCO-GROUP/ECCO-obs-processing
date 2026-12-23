# Granule revisions are content checksums, found by probing when not published

Most providers publish little about a file. CMR usually gives a checksum and a temporal extent,
but not always. THREDDS catalogs and HTML directory listings give a URL, a modified time, and
sometimes a size. The legacy harvesters filled the gap from the filename, with a date regex per
Dataset, and treated a newer modified time as a new version.

Neither is used here. Filenames name the end of coverage, a processing time, or a cycle often
enough that they cannot be data dates. A modified time changes when a provider touches,
re-stamps, or re-copies a file, so a revision based on it rebuilds Records whose data never
changed; CMR's `revision-id` has the same fault for metadata-only edits.

Instead a Granule's revision is always a content checksum, written with its algorithm
(`md5:...`). When the listing publishes one, it is used as is. When it does not, discovery
probes the file: it downloads it, checksums it, and reads its coverage from the file's own
metadata. The download is cached for the build. A modified time or size from the listing only
decides when to probe again; it never becomes the revision. A provider switching checksum
algorithm changes every revision at once, which the run-size hold catches.

A Granule's identity is its provider's stable name: the `GranuleUR` in CMR, and the file's
basename within its collection for scraped listings. Not the URL or path, because directory
layouts get reorganised and a path identity would turn that into a withdrawal and rebuild of
every Granule. Two files with the same basename in one listing make it incomplete. A Granule
lost from a listing whose checksum matches a new file is recorded as moved, keeping its
identity, rather than withdrawn and seen again.

The cost is that new files without published metadata are downloaded at discovery rather than
when a Record needs them, so the cache must hold a file until it is built.
