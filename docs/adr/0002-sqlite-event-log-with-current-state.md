# Pipeline state is a SQLite event log with current-state tables, written by one process

Solr is replaced by SQLite in WAL mode. An append-only `event` table (seen, revised, withdrawn,
built, failed, waiting, no-data, superseded, quarantined, each with a reason and run ID) is the
source of truth. Current-state tables for Granules, Records, and Exports are updated in the same
transaction as each event, rather than computed as a view over the log, because planning queries
every Record of every Dataset on every run and replaying the full history each time does not
scale. A test replays the log from empty and requires identical current-state tables.

Access is through SQLAlchemy Core, not the ORM, so every query is explicit and the same code
runs on Postgres if several machines ever need to write. Schema changes are Alembic migrations
from the first table. Only the apply step's parent process writes; workers return results. This
carries over ECCO-obs-pipeline ADR 0001, where per-worker Solr writes took Solr down during a
full reprocess, and it keeps SQLite's single-writer limit from mattering.
