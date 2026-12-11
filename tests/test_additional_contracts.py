from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from tg_secretary.profile import approved_profile
from tg_secretary.schema import Authorization, Card, Chat, Draft, Lead, LinkCode, Part
from tg_secretary.store import AUTH_PURPOSE
from tg_secretary.telegram import Outcome
from tg_secretary.work import begin_generation, begin_notification, finish_notification

from conftest import NOW
from test_acceptance import (
    FRESH, LATER, allow, chat_id, command, confirmed_destination, handoff, incoming, issued_code, rows, save, setup,
)


def test_v19_known_rejection_is_terminal_and_visible(store):
    setup(store)
    confirmed_destination(store)
    handoff(store)
    key, _ = begin_notification(store, LATER)
    finish_notification(store, key, Outcome("failed", "telegram_send_rejected"), LATER)
    assert not begin_notification(store, LATER)
    assert rows(store, Part)[0].state == "failed"
    assert "telegram_send_rejected" in store.status()


def test_v21_v22_concurrent_handoffs_and_code_presentations(store):
    setup(store)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [future.result() for future in [pool.submit(handoff, store), pool.submit(handoff, store)]]
    assert sorted([a[0], b[0]]) == [200, 201]
    assert a[1] == b[1] and len(rows(store, Card)) == 1
    code = issued_code(store, a[1]["lead_id"])

    def present(telegram_id):
        with store.transaction() as (session, state):
            return store.business_event(session, state, incoming(9, code, chat=telegram_id), LATER)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ongoing = [pool.submit(present, telegram_id) for telegram_id in (101, 102)]
        attempts = [future.result() for future in ongoing]
    replies = [item[-1] for item in attempts if item[-1]]
    assert len(replies) == 1
    save(store, command(replies[0].actions[0][1], callback="verified"), at=LATER)
    assert len([item for item in rows(store, LinkCode) if item.closed]) == 1
    assert rows(store, Lead)[0].linked_telegram_chat_id in {101, 102}


def test_context_previous_reply_and_threads_requires_both_scopes(store):
    setup(store)
    _, receipt = handoff(store, {"external_source_id": "lead-extra", "original_request": "Нужен перенос",
                                 "offer": "Синтетический ранний оффер"})
    code = issued_code(store, receipt["lead_id"])
    reply, = save(store, incoming(5, code), at=NOW)
    save(store, command(reply.actions[0][1], callback="confirmed"))
    allow(store, n=6, scopes="message_text,threads_context")
    cid = chat_id(store)
    save(store, incoming(7, "Предыдущий ответ секретаря", author="secretary"), incoming(8, "Хочу продолжить"))
    first = begin_generation(store, cid, FRESH, LATER)
    assert first
    seen = str(first.evidence)
    assert "Предыдущий ответ секретаря" in seen
    assert "Синтетический ранний оффер" not in seen
    with store.transaction() as (session, state):
        session.add(Authorization(chat_id=cid, subject=state.owner, recipient=store.settings.qwen_base_url,
                                  purpose=AUTH_PURPOSE, categories=["message_text", "threads_context"],
                                  proof="synthetic-owner-permission", expires=NOW + timedelta(days=1)))
    save(store, incoming(9, "Продолжим", at=LATER), at=LATER)
    second = begin_generation(store, cid, FRESH, LATER + timedelta(seconds=3))
    assert second
    assert "Синтетический ранний оффер" in str(second.evidence)


def test_v29_imports_only_approved_profile_rows(tmp_path):
    profile = tmp_path / "profile.md"
    policy = tmp_path / "policy.md"
    profile.write_text(
        "## Каталог подтверждённых предложений\n"
        "| Диагностика | По запросу | Диагностика по заявке. | — | Обсудите диагностику с владельцем. | SOURCE, 11.12 |\n"
        "| Услуга | — | Непроверенное предложение. | — | — | — |\n"
        "## Выбор следующего шага\n", encoding="utf-8",
    )
    policy.write_text("## Стиль и прозрачность\n- Обращайтесь на «вы».\n"
                      "## Утверждаемые параметры\n", encoding="utf-8")
    with pytest.raises(ValueError, match="approval_reference_required"):
        approved_profile(profile, policy, "v1", "")
    approved = approved_profile(profile, policy, "v1", "synthetic-approval")
    assert approved["offers"] == {"Диагностика:description": "Диагностика по заявке.",
                                   "Диагностика:next_step": "Обсудите диагностику с владельцем."}
    assert approved["instructions"] == "Обращайтесь на «вы»."
