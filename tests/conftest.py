import os
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tg_secretary.config import Settings
from tg_secretary.schema import Base
from tg_secretary.store import Store


NOW = datetime(2026, 12, 11, 9, tzinfo=timezone.utc)


@pytest.fixture
def qa_url():
    url = os.getenv("V1_TEST_DATABASE_URL")
    admin = os.getenv("MIGRATION_DATABASE_URL")
    if not url or not admin:
        pytest.skip("requires the disposable runner scripts/verify-local-postgres.py")
    for value in (url, admin):
        parsed = make_url(value)
        if parsed.database != "secretary_v1_synthetic" or parsed.host != "127.0.0.1":
            raise ValueError("synthetic tests require a dedicated loopback database")
    engine = create_engine(admin, hide_parameters=True)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE " + ", ".join(Base.metadata.tables) + " RESTART IDENTITY CASCADE"))
    engine.dispose()
    return url


@pytest.fixture
def store(qa_url):
    settings = Settings(
        database_url=qa_url, telegram_owner_id=71, test_chat_ids="101,102", notify_chat_id=71,
        notify_bot_token="0000:synthetic", threads_key="threads-synthetic-key-not-for-use",
        qwen_base_url="https://synthetic.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
        silence_seconds=2, series_seconds=6, qwen_input_tokens=16000,
    )
    result = Store(settings)
    result.initialize()
    yield result
    result.engine.dispose()
