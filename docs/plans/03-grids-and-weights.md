# 03 Grids and weights

Goal: Grids as flat cell lists, footprint-mean weights as sparse matrices keyed by source-grid
hash, and along-track binning behind the same interface. Reproduces legacy mapping numerically.

Done when: the golden fixture input mapped with the new weights matches the golden output within
a physical tolerance (mm of SSH, agreed before the test is written, not tuned to pass), and the
llc binary writer reproduces a legacy llc90 binary byte for byte.

## Steps

1. **Grid description.** `Grid` with cell centers, corners, wet mask, `name` from the netCDF
   attribute, and a hash over geometry and mask. Loading resolves by `name`, never by filename.
   Test first: every file in `grids/` loads; the hash is stable across loads and changes when one
   wet cell flips.

2. **llc layout and binary writer.** Flat-to-compact ordering for llc90/270/540, big-endian
   `>f4` writer. This is the `ecco-v4-py` replacement check from the baseline.
   Test first: a legacy llc90 binary from ECCO-obs-pipeline is reproduced byte for byte from its
   netCDF. If this fails and can't be fixed cheaply, stop and reconsider `ecco-v4-py`.

3. **Source grid from the file.** Read lat/lon coordinates (1-D or 2-D) and hash them; no
   `area_extent`, `dims`, `proj_info`, or `transpose`.
   Test first: two files on the same grid hash equal; a one-cell change in coordinates does not.

4. **Footprint weights.** Port legacy's pyresample neighbour search to produce a
   `scipy.sparse.csr_matrix`, cached by (source hash, Grid hash, method version).
   Test first: a constant field maps to that constant on every covered wet cell; rows sum to 1;
   applying to the golden input matches the golden output within tolerance.

5. **Along-track binning.** Point-to-cell nearest binning per Granule (ECCO-obs-pipeline ADR
   0002, carried over in 00), returning the same result type as weighted mapping.
   Test first: points in one cell average; points outside the Grid are dropped and counted.

## Out of scope

Conservative remapping and xESMF (after cutover, per-Field scientific decision).
