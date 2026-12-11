import asyncio
from datetime import timedelta
from types import SimpleNamespace

from cryptography.fernet import Fernet
from pydantic import SecretStr
import pytest

from tg_secretary.app import publish_policy
from tg_secretary.erase import Erasures, clean
from tg_secretary.runtime import Runtime
from tg_secretary.schema import Draft
from tg_secretary.telegram import Deletion, Envelope, OwnerReply

from conftest import NOW
from test_acceptance import LATER, allow, chat_id, command, completion, generate, handoff, incoming, rows, save, setup


@pytest.mark.parametrize("offer,answer,accepted", (
    ("Запишитесь на диагностику: https://owner.example/diagnostic",
     "Запишитесь на диагностику: https://owner.example/diagnostic", True),
    ("Запишитесь на диагностику: https://owner.example/diagnostic",
     "Запишитесь на диагностику: https://different.example/diagnostic", False),
    ("Узнайте о TRUE SPACE: https://owner.example/true-space",
     "Узнайте о TRUE SPACE: https://owner.example/true-space?added=1", False),
    ("Узнайте о TRUE SPACE: https://owner.example/true-space",
     "Узнайте о TRUE SPACE: https://owner.example/true-space", True),
    ("Узнайте о TRUE SPACE: https://owner.example/true-space",
     "Узнайте о TRUE SPACE: https://owner.example/true-space Другой текст.", False),
))
def test_profile_publish_and_generation_gate_exact_approved_public_links(store, tmp_path, offer, answer, accepted):
    profile = tmp_path / "profile.md"
    policy = tmp_path / "policy.md"
    profile.write_text(
        "## Каталог подтверждённых предложений\n"
        f"| Диагностика | По запросу | — | — | {offer} | approved-source |\n"
        "## Выбор следующего шага\n", encoding="utf-8",
    )
    policy.write_text("## Стиль и прозрачность\n- Обращайтесь на «вы».\n"
                      "## Утверждаемые параметры\n", encoding="utf-8")
    setup(store, "APPROVAL")
    publish_policy(store, SimpleNamespace(profile=profile, policy=policy, version="v1", approval_ref="owner-ref"))
    allow(store)
    save(store, incoming(2, "Как обсудить мою заявку?"))
    generate(store, outcome=completion(answer))
    draft, = rows(store, Draft)
    assert bool(draft.text) is accepted
    if accepted:
        assert draft.text.endswith(answer)
    else:
        assert draft.reason == "unverified_terms"


@pytest.mark.parametrize("url", ("http://owner.example/diagnostic", "https://owner.example@other.example/private",
                                 "https://127.0.0.1/private", "https://server.internal/path"))
def test_unsafe_approved_url_cannot_be_published(url):
    from tg_secretary.policy import checked_answer

    phrase = f"Уточните условия: {url}"
    with pytest.raises(ValueError, match="answer_risk_rejected"):
        checked_answer(phrase, {"next": phrase}, first=False)


@pytest.mark.parametrize("source", ("telegram", "threads"))
async def test_owner_reply_rechecks_each_part_after_source_deletion(store, tmp_path, source):
    store.settings.erasure_register = tmp_path / "markers"
    store.settings.erasure_key = SecretStr(Fernet.generate_key().decode())
    store.removals = Erasures.initialize(store.settings)
    setup(store)
    if source == "telegram":
        save(store, incoming(2, "🚀" * 3000))
        identifier = chat_id(store)
        read = f"/context {identifier} 1"
    else:
        status, payload = handoff(store, {
            "external_source_id": "long-thread", "source_conversation": ["source context " * 160] * 5,
        })
        assert status == 201
        identifier = payload["lead_id"]
        read = f"/context {identifier}"

    started, released = asyncio.Event(), asyncio.Event()
    sent = []

    class FakeTelegram:
        calls = 0

        async def updates(self, offset):
            self.calls += 1
            if self.calls == 1:
                return [Envelope(offset, command(read))]
            return [Envelope(offset, Deletion("fixture", 101, (2,)))] if source == "telegram" else []

        async def owner_reply(self, part: OwnerReply):
            sent.append(part)
            started.set()
            await released.wait()

    runtime = Runtime(store, FakeTelegram(), clock=lambda: LATER)
    assert await runtime.poll_once() == 1
    assert runtime.owner_replies.qsize() >= 2
    first = asyncio.create_task(runtime.deliver_owner_once())
    try:
        await asyncio.wait_for(started.wait(), 2)
        if source == "telegram":
            assert await asyncio.wait_for(runtime.poll_once(), 2) == 1
        else:
            clean(store, LATER, lead_id=identifier)
    finally:
        released.set()
        assert await first
    while not runtime.owner_replies.empty():
        assert not await runtime.deliver_owner_once()
    assert len(sent) == 1
