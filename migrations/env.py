import os

from alembic import context
from sqlalchemy import create_engine, pool

from tg_secretary.schema import Base


def run():
    url = os.environ["MIGRATION_DATABASE_URL"]
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("PostgreSQL migration DSN required")
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(url, poolclass=pool.NullPool, hide_parameters=True)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run()
