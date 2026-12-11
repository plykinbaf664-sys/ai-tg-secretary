import os
from pathlib import Path
import subprocess

from cryptography.fernet import Fernet, InvalidToken
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from tg_secretary.config import Settings
from tg_secretary.erase import Erasures, clean
from tg_secretary.restore import restore_archive, restore_targets
from tg_secretary.schema import Base, Card, Chat, Draft, Event, Lead, Message, Part
from tg_secretary.store import Store

from conftest import NOW
from test_acceptance import LATER, approve, chat_id, handoff, prepare_approval, rows
from tg_secretary.work import begin_send


def test_restore_dsn_identity_before_mutation():
    app = "postgresql+psycopg://app:pass@127.0.0.1:5421/source"
    bad = "postgresql+psycopg://owner:pass@127.0.0.1:5421/another"
    with pytest.raises(ValueError, match="mismatch"):
        restore_targets(app, bad)


def test_encrypted_predated_backup_and_erasure_after_restore(store, tmp_path, monkeypatch):
    admin = make_url(os.environ["MIGRATION_DATABASE_URL"])
    assert admin.host == "127.0.0.1" and admin.database == "secretary_v1_synthetic"
    settings = store.settings
    settings.erasure_register = tmp_path / "external-register"
    settings.erasure_key = Settings.model_fields["erasure_key"].annotation(Fernet.generate_key().decode())
    store.removals = Erasures.initialize(settings)
    draft = prepare_approval(store)
    approve(store, draft.id)
    removed = chat_id(store)
    cached_rows = rows(store, Message)
    assert cached_rows and draft.id
    # Capture the real PostgreSQL dump in memory and persist only an encrypted copy.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update(PGHOST=admin.host, PGPORT=str(admin.port), PGDATABASE=admin.database,
               PGUSER=admin.username, PGPASSWORD=admin.password)
    dumped = subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-privileges",
                             "--exclude-schema=secretary_evidence"],
                            env=env, capture_output=True, check=True).stdout
    assert dumped.startswith(b"PGDMP")
    archive = tmp_path / "snapshot.enc"
    cipher = Fernet(Fernet.generate_key())
    archive.write_bytes(cipher.encrypt(dumped))
    with pytest.raises(InvalidToken):
        Fernet(Fernet.generate_key()).decrypt(archive.read_bytes())
    clean(store, LATER, chat_id=removed)
    assert not rows(store, Message) and not rows(store, Card) and not rows(store, Draft)
    # Restore a distinct empty database, as the operator's isolation procedure requires.
    restore_db = "secretary_v1_restored"
    role = make_url(settings.database_url.get_secret_value()).username
    assert role == "secretary_app"
    engine = create_engine(admin, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {restore_db}"))
    engine.dispose()
    restore_admin = admin.set(database=restore_db)
    restore_app = make_url(settings.database_url.get_secret_value()).set(database=restore_db)
    engine = create_engine(restore_admin)
    with engine.begin() as conn:
        conn.execute(text("GRANT USAGE ON SCHEMA public TO secretary_app"))
        conn.execute(text("ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO secretary_app"))
        conn.execute(text("ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT ON SEQUENCES TO secretary_app"))
    engine.dispose()
    isolated = settings.model_copy(update={"database_url": Settings.model_fields["database_url"].annotation(
        restore_app.render_as_string(hide_password=False)),
    })
    monkeypatch.setenv("MIGRATION_DATABASE_URL", restore_admin.render_as_string(hide_password=False))
    staged = tmp_path / "transient-synthetic-staging"
    staged.write_bytes(cipher.decrypt(archive.read_bytes()))
    restore_archive(isolated, staged)
    staged.unlink()
    # Observe the pre-barrier archive directly through the isolated migration connection.
    # Store transactions also enforce the latest ledger and would already hide those rows.
    engine = create_engine(restore_admin)
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM messages")) > 0
        assert conn.scalar(text("SELECT count(*) FROM drafts")) > 0
    engine.dispose()
    restored = Store(isolated, Erasures(isolated))
    clean(restored, LATER, restore=True)
    for model in (Chat, Draft, Message, Card, Part):
        assert not rows(restored, model)
    with restored.transaction() as (_, state):
        assert state.mode == "OBSERVE" and state.paused and not state.qwen_ready
    assert not begin_send(restored, draft.id, None, LATER)
    restored.engine.dispose()


def test_retirement_stops_restored_ingest_and_discards_queues(store, tmp_path):
    from pydantic import SecretStr
    from test_acceptance import incoming, save

    store.settings.erasure_register = tmp_path / "ledger"
    store.settings.erasure_key = SecretStr(Fernet.generate_key().decode())
    store.removals = Erasures.initialize(store.settings)
    prepare_approval(store)
    handoff(store)
    clean(store, LATER, retire=True)
    assert "retired" in Erasures(store.settings).marks
    assert handoff(store)[0] == 410
    save(store, incoming(4, "No longer accepted"), at=LATER)
    for model in (Chat, Draft, Message, Card, Part, Lead, Event):
        assert not rows(store, model)
