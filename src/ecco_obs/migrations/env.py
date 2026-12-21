from alembic import context

from ecco_obs.state import metadata

# state.upgrade and state.downgrade pass an open connection; there is no alembic.ini.
connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
