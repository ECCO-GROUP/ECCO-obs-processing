# The inverse barometer is synthesised from MERRA2 with the solar air tide removed

From ECCO-obs-pipeline ADRs 0003 and 0004, which hold the measurements.

NASA-SSH along-track `ssha` arrives with the dynamic atmospheric correction (`dac`) applied.
ECCO wants a static inverse barometer, so the correction is `ssha - dac + ib`. The producer's
`inv_bar_cor` is not used for `ib`: it steps by 0.93 mm at the Jason-3 to Sentinel-6a handover
on 2022-03-28, about 2 mm of apparent GMSL drift, and the high-latitude collections lack it.
`dac` has no step.

`ib = -(P - P_ref) / (rho g)`, with rho = 1025 kg/m^3 and g = 9.80665 m/s^2 (9.948 mm/hPa),
from hourly MERRA2 sea-level pressure. `P_ref` is the ocean-weighted mean pressure at each hour.

The solar air tides S1, S2, and S3 are removed from the pressure field before sampling. The DAC
is forced without them and MERRA2 keeps them; MERRA2's S2 is 13 mm of IB at the equator, which
the reference orbit aliases into a 7 mm, 59-day GMSL oscillation. They are removed from the
field, not from each sample's IB, or `P_ref` would keep a tide the local pressure has lost. The
fit is per cell, three harmonics with annual and semiannual modulation, so there are no monthly
steps. Lunar M2 stays, since the DAC keeps it.

Rejected:

- A 24-hour mean of pressure. It removes the tides but also real sub-daily variability, worst at
  high latitude (rms against `inv_bar_cor` 12.3 to 19.7 mm in 90S-60S).
- An instantaneous IB from raw MERRA2. It keeps the full 7 mm alias.
- A per-mission offset on `inv_bar_cor`. It bakes a fitted constant into a geophysical
  correction and does nothing for collections without the field.

Not validated poleward of 66.15 degrees, where the reference-mission data stops. About 0.4 mm
of tide-model inconsistency remains: GOT5.6D assumes the full DAC, so any IB leaves a small
air tide uncancelled. That was equally true of `inv_bar_cor`.
