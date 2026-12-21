# ECCO observation processing

Finds new and revised observations from providers, maps them onto ECCO model Grids, and assembles
annual files with daily records and monthly means for ECCO, recording what every output was built
from.

## Language

**Dataset**:
One provider product as ECCO consumes it, declared by one spec. A provider's new version is a new
Dataset.
_Avoid_: source, product

**Field**:
One variable of a **Dataset** that ECCO receives (e.g. sea ice concentration).

**Grid**:
An ECCO model grid that **Fields** are mapped onto, identified by its netCDF `name` attribute.

**Granule**:
One file a provider serves, at the provider's own time resolution, with its own identity and
revision. Matches CMR's usage.
_Avoid_: source file

**Step**:
One position on a **Dataset**'s time axis: one UTC calendar day for a daily Dataset, one calendar
month for a monthly one.

**Step inputs**:
The (**Granule**, **Selector**, **Role**) entries that make up one **Dataset**'s data for one
**Step**. Shared by every **Field** and **Grid** of that Step.

**Selector**:
Which part of a **Granule** belongs to a **Step**: the whole file, a group, or a time index.

**Role**:
What one entry of the **Step inputs** is for, such as `north` or `south`; the merge and
completeness rules are written in terms of Roles. Most **Datasets** have a single Role.
_Avoid_: hemisphere (as a selector)

**Record**:
One **Dataset**'s data on one **Grid** for one daily or monthly time step, with a status and a
fingerprint. Each Record becomes one record of an **Export**.
_Avoid_: slot; "record" for a database row or provenance entry (say row or event)

**Export**:
One annual file delivered to ECCO, identified by **Dataset**, **Grid**, year, and format (daily
netCDF, daily binary, monthly-mean netCDF, monthly-mean binary).
_Avoid_: output, aggregation

## Relationships

- A **Dataset** has many **Fields** and many **Records** on each **Grid**
- A **Step** has exactly one set of **Step inputs**, which fills one **Record** on each **Grid**
- A **Granule** can feed many **Steps** (a monthly file cut into days) and a **Step** can need many
  **Granules** (north and south files)
- An **Export** is assembled from the **Records** of one **Dataset**, **Grid**, and year

## Example dialogue

> **Dev:** "The north **Granule** for G02202 on 2024-03-05 was revised. Which **Records** rebuild?"
> **Scientist:** "That day's **Record** on every **Grid**. Its **Step inputs** list the north and
> south Granules by **Role**, so both are remapped and merged again; nothing else changes."

## Flagged ambiguities

- "Granule" in ECCO-obs-pipeline meant one harvested file, and harvest rewrote files so that one
  file was one day. Here a **Granule** is the provider's file as served; cutting it into
  **Steps** is the job of **Step inputs**.

- "Transformation" in ECCO-obs-pipeline meant a Solr record, a pipeline stage, and the act of
  regridding. Retired: say mapping for the act; the stage and record no longer exist.
- "Output" in the redesign document covered both a **Record** and an **Export**. Resolved: they
  are distinct, with separate fingerprints and rebuild rules.
