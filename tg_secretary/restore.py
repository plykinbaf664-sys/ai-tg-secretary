import os
from pathlib import Path
import subprocess

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def restore_targets(application, migration):
    urls = tuple(make_url(url) for url in (application, migration))
    for url in urls:
        if (url.drivername != "postgresql+psycopg" or not url.host or not url.database
                or not url.username or not url.password or url.query):
            raise ValueError("restore_dsn_invalid")
    app, owner = urls
    address = lambda url: (url.host, url.port or 5432, url.database)
    if address(app) != address(owner) or app.username == owner.username:
        raise ValueError("restore_dsn_mismatch")
    return urls


def restore_archive(settings, archive: Path):
    if settings.enable_network:
        raise RuntimeError("restore_requires_network_disabled")
    application, migration = restore_targets(settings.database_url.get_secret_value(), os.environ["MIGRATION_DATABASE_URL"])
    identities = []
    for url in (application, migration):
        engine = create_engine(url, hide_parameters=True)
        try:
            with engine.connect() as conn:
                identities.append(conn.execute(text("SELECT current_database(), inet_server_addr(), inet_server_port()")).one())
                objects = conn.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"))
                if objects != 0:
                    raise RuntimeError("restore_requires_empty_database")
        finally:
            engine.dispose()
    if identities[0] != identities[1]:
        raise RuntimeError("restore_database_mismatch")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update(PGHOST=migration.host, PGPORT=str(migration.port or 5432), PGDATABASE=migration.database,
               PGUSER=migration.username, PGPASSWORD=migration.password)
    result = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
                             "--single-transaction", "--dbname", migration.database, str(archive)],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError("pg_restore_failed")
