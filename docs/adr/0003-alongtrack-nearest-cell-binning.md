# Along-track Datasets are mapped by nearest-cell binning, not the radius-gather core

From ECCO-obs-pipeline ADR 0002.

Gridded Datasets are mapped target to source: each Grid cell gathers the source points within a
radius, through pyresample. Along-track altimetry has 1-D samples on a ground track that differs
in every Granule. Those are mapped source to target: each valid sample goes to its nearest Grid
cell, and each cell takes the mean of its samples. Cells with no samples are NaN.

The nearest-cell search runs on 3-D unit vectors, not lon/lat degrees. A lon/lat tree is wrong
at the antimeridian, makes a distance cap depend on latitude, and distorts "nearest" near the
poles. A sample farther than its cell's own radius is dropped, so off-domain and over-land
samples are not smeared into a distant coastal cell.

Reusing the radius-gather core was rejected. It lets one sample land in several cells or none,
its neighbour bound assumes a 2-D source density a track does not have, and it needs a
nearest-neighbour fallback and a guard for degenerate Granules. Binning needs none of that.

Along-track weights are never reused across Granules. Changing the binning is a mapping-core
version bump and rebuilds every along-track Record.
