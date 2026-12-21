# MERRA2 is a native-grid store the pipeline maintains, and Steps it does not cover wait

From ECCO-obs-pipeline ADR 0004, which holds the validation.

The IB of [ADR 0004](0004-inverse-barometer-from-merra2.md) reads MERRA2 sea-level pressure from
a store this pipeline keeps. Daily `M2I1NXASM` v5.12.4 Granules are found through CMR
(C1276812820-GES_DISC, doi:10.5067/3Z173KIE2TPD), and only SLP is fetched through OPeNDAP, 8 MB
a day against 207 MB. Granule names come from CMR, because the stream id in them changes by era
and for reissued months. Each day is validated (shape, 00-23Z, 80-110 kPa, grid origin) and
stored with its source Granule and a checksum of its values. Ocean fraction comes once from
`M2C0NXASM` (doi:10.5067/ME5QX6Q5IGGU).

The IB is sampled on the native grid, bilinear in space with longitude wrap and linear in time.
The air tide is one fixed climatology, the mean of per-year fits over 1992-2025, and is not refit
when MERRA2 extends.

MERRA2 is a dependency, not a Dataset: it has no Fields or Exports. The checksums of the days a
Record read and the climatology id are in that Record's fingerprint, so a reissued day rebuilds
exactly the Records that read it. The climatology is refit by hand, with a warning once 5% of
its fit-period days have been reissued; one reissued month moves it by far less than 0.1 mm.

A Step whose next midnight is past the store's coverage is waiting, not failed. MERRA2 lags by
about a month, so failing would report the newest month as failed every week. An SLP climatology
as a fallback was rejected: the anomalies are the signal, and every such Record would change
when the real data arrived. An Export never mixes Records built with two IB methods.

The external llc90 SLP binaries were rejected: their regrid step is not ours to run, nobody
outside can rebuild them, and llc90 is coarser than the source. No MERRA2 data goes in git or is
published; outputs cite Gelaro et al. (2017, doi:10.1175/JCLI-D-16-0758.1) and record the days
and climatology used.
