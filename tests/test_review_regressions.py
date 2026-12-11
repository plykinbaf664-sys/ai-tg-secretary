import asyncio
from datetime import timedelta
import json

import httpx
import pytest

from tg_secretary.context import facts_for
from tg_secretary.erase import Erasures, clean, purge
from tg_secretary.policy import checked_answer
from tg_secretary.qwen import Qwen
from tg_secretary.runtime import Runtime
from tg_secretary.schema import Authorization, Card, Draft, Fact, Message, Part
from tg_secretary.telegram import Envelope, Outcome
from tg_secretary.work import begin_generation, begin_notification, finish_generation, finish_notification

from conftest import NOW
from test_acceptance import (
    FRESH, LATER, allow, chat_id, command, completion, confirmed_destination, generate, incoming,
    prepare_approval, rows, save, setup,
)
from test_transports import fixture_settings


@pytest.mark.parametrize("answer", (
    "Спасибо, платёж получен.",
    "Вы уже оплатили счёт?",
    "Подскажите, кто придёт на подтверждённую встречу?",
    "Если я правильно понял, оплата прошла.",
    "Когда вы придёте на встречу?",
    "Какие отделы вы хотите подключить, платёж уже получен?",
))
def test_unsupported_clauses_never_pass_autonomous(answer):
    with pytest.raises(ValueError):
        checked_answer(answer, {}, first=False, autonomous=True)


def test_safe_novel_question_preserved():
    answer = "Спасибо! Какие отделы вы хотите подключить в первую очередь?"
    assert checked_answer(answer, {}, first=False, autonomous=True) == answer


@pytest.mark.parametrize("body", ("Компания не Ромашка.", "Ваша компания Ромашка?",
                                   "Если компания Ромашка, пришлите уточнение."))
def test_negated_question_conditional_claims_are_uncertain(store, body):
    setup(store)
    allow(store)
    save(store, incoming(2, body))
    ref = "m:2:1"
    generate(store, outcome=completion(facts=[{"kind": "fact", "topic": "Компания", "value": "Ромашка",
                                               "status": "confirmed", "evidence": [ref]}], evidence=[ref]))
    item, = rows(store, Fact)
    assert item.status == "uncertain"
    with store.transaction() as (session, _):
        data = facts_for(session, item.chat_id)
    assert "Ромашка" in data["hypotheses"][0]
    assert not data["facts"]


def test_purge_erases_expired_payload_from_all_live_derivatives(store):
    setup(store)
    allow(store)
    store.settings.retention_days = 1
    old = NOW - timedelta(days=2)
    distinctive = "Историческая договорённость о переносе СИГНАЛУНИКАЛЬНЫЙ"
    save(store, incoming(2, distinctive, at=old), at=NOW)
    save(store, incoming(3, "Подскажите про перенос"), at=NOW)
    generate(store)
    assert distinctive in str(rows(store, Draft)[0].evidence)
    assert distinctive in "\n".join(part.text for part in rows(store, Part))
    purge(store, LATER)
    assert all(distinctive not in (item.text or "") for item in rows(store, Message))
    assert all(distinctive not in str((draft.evidence, draft.decision, draft.text)) for draft in rows(store, Draft))
    assert all(distinctive not in part.text for part in rows(store, Part))
    assert any(item.text == "Подскажите про перенос" for item in rows(store, Message))


def test_restore_requires_fresh_authorization_and_provider_proofs(store, tmp_path):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    store.settings.erasure_register = tmp_path / "markers"
    store.settings.erasure_key = SecretStr(Fernet.generate_key().decode())
    store.removals = Erasures.initialize(store.settings)
    setup(store)
    allow(store)
    confirmed_destination(store)
    assert rows(store, Authorization)
    clean(store, LATER, restore=True)
    with store.transaction() as (_, state):
        assert not state.qwen_ready and not state.qwen_fingerprint
        assert not store.notify_confirmed(state)
    assert not rows(store, Authorization)


@pytest.mark.parametrize("method", ("notify_once", "propose_once"))
async def test_slow_owner_delivery_never_blocks_inbound_pause_or_revocation(store, method):
    prepare_approval(store)
    confirmed_destination(store)
    started, released = asyncio.Event(), asyncio.Event()

    class Transport:
        async def send(self, target):
            started.set()
            await released.wait()
            return Outcome("retry", "telegram_rate_limit", retry_after=2)

        async def updates(self, offset):
            return [Envelope(offset, command("/pause")), Envelope(offset + 1, incoming(9, "/revoke", at=LATER))]

        async def owner_reply(self, reply):
            pass

    transport = Transport()
    runtime = Runtime(store, transport, notify=transport, clock=lambda: LATER)
    task = asyncio.create_task(getattr(runtime, method)())
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert await asyncio.wait_for(runtime.poll_once(), 2) == 2
    finally:
        released.set()
        await task
    with store.transaction() as (_, state):
        assert state.paused
    assert all(item.revoked == LATER for item in rows(store, Authorization))
    assert all(item.owner_delivery != "retry" for item in rows(store, Draft))


def model_response(usage):
    return {"model": "qwen3.8-flash", "usage": usage, "choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"route": "no_reply", "answer": None, "context": {"summary": "", "evidence": []},
                               "client_intelligence": [], "safety": {"level": "low", "reasons": []}}),
    }}]}


@pytest.mark.parametrize("usage", (
    {"total_tokens": 101, "prompt_tokens": True, "completion_tokens": 100},
    {"total_tokens": 10, "prompt_tokens": 11, "completion_tokens": -1},
    {"total_tokens": 50, "prompt_tokens": 50, "completion_tokens": 1},
    {"total_tokens": 100, "prompt_tokens": "30", "completion_tokens": 70},
    {"total_tokens": 1001, "prompt_tokens": 0, "completion_tokens": 1001},
    {"total_tokens": 11901, "prompt_tokens": 11900, "completion_tokens": 1},
))
async def test_invalid_model_usage_does_not_release_budget(usage):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=model_response(usage)))
    async with httpx.AsyncClient(transport=transport) as client:
        result = await Qwen(fixture_settings(), client).complete([], {})
    assert result.decision is None and result.used is None and result.reason


async def test_model_deadline_includes_response_body():
    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(0.6)
            yield b" "
            await asyncio.sleep(0.6)
            yield json.dumps(model_response({"total_tokens": 30, "prompt_tokens": 20, "completion_tokens": 10})).encode()

    settings = fixture_settings()
    settings.qwen_timeout_seconds = 1
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=SlowBody()))) as client:
        answer = await Qwen(settings, client).complete([], {})
    assert answer.decision is None and answer.used is None


def test_expired_current_model_response_escalates(store):
    setup(store)
    allow(store)
    save(store, incoming(2, "Вопрос про интеграцию"))
    generation = begin_generation(store, chat_id(store), FRESH, LATER)
    assert generation
    finish_generation(store, generation, completion(), LATER + timedelta(minutes=16))
    assert rows(store, Draft)[0].reason == "qwen_result_expired"
    assert rows(store, Card)[0].kind == "owner"


def test_429_retries_charge_each_durable_attempt(store):
    setup(store)
    confirmed_destination(store)
    store.settings.sends_per_minute = 2
    save(store, incoming(2, "Первое обращение"), incoming(2, "Второе обращение", chat=102))
    for telegram in (101, 102):
        assert begin_generation(store, chat_id(store, telegram), FRESH, LATER) is None
    key, _ = begin_notification(store, LATER)
    retry = Outcome("retry", "telegram_rate_limit", retry_after=1)
    finish_notification(store, key, retry, LATER)
    again = LATER + timedelta(seconds=1)
    key2, _ = begin_notification(store, again)
    assert key == key2
    finish_notification(store, key, retry, again)
    assert begin_notification(store, again + timedelta(seconds=1)) is None


def test_running_store_reads_external_erasure_before_processing_another_event(store, tmp_path):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    store.settings.erasure_register = tmp_path / "markers"
    store.settings.erasure_key = SecretStr(Fernet.generate_key().decode())
    store.removals = Erasures.initialize(store.settings)
    prepare_approval(store)
    operator = Erasures(store.settings)
    operator.append([operator.mark_chat(71, "fixture", 101)])
    save(store, incoming(99, "Should not return"), at=LATER)
    assert not rows(store, Message) and not rows(store, Draft)
