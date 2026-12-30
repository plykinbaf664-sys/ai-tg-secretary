"""Opt-in cross-process check driven by the disposable Revenue PostgreSQL runner."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from uuid import uuid4
from urllib.parse import urlsplit

from aiogram.types import Update
import httpx
import pytest
from pydantic import SecretStr

from tg_secretary.config import Settings
from tg_secretary.revenue import connection_fingerprint
from tg_secretary.runtime import Runtime
from tg_secretary.schema import Chat, Draft, RevenueCommand
from tg_secretary.store import Store
from tg_secretary.telegram import Deletion, Envelope, Outcome, normalize
from test_acceptance import FRESH, approve, command, completion, incoming, rows, save


pytestmark = pytest.mark.skipif(not os.environ.get("REVENUE_E2E_ORIGIN"), reason="requires isolated cross-repository runner")


class LocalTelegram:
    def __init__(self):
        self.pending = []
        self.delivered = []

    async def updates(self, _offset):
        batch, self.pending = self.pending, []
        return batch

    async def connection(self, connection_id):
        assert connection_id == FRESH.id
        return FRESH

    async def send(self, target):
        assert target.chat == 101
        self.delivered.append(target)
        return Outcome("sent", "synthetic_transport", 9000 + len(self.delivered))


class LocalQwen:
    def __init__(self, offer_id):
        self.offer_id = offer_id
        self.policies = []

    async def complete(self, evidence, policy):
        self.policies.append(policy)
        refs = [item["id"] for item in evidence if item["author"] == "client"
                and item["text"] == "Меня интересует обучение."]
        assert len(refs) == 1
        return completion(facts=[{"kind": "recommendation", "topic": "revenue_offer", "value": self.offer_id,
                                  "status": "open", "evidence": refs}], evidence=refs)


class ManualClock:
    def __init__(self):
        self.time = datetime.now(timezone.utc).replace(microsecond=0)

    def __call__(self):
        return self.time

    def advance(self):
        self.time += timedelta(seconds=3)


async def test_one_customer_through_real_runtime_revenue_http_and_sales_cli(qa_url):
    origin = os.environ["REVENUE_E2E_ORIGIN"]
    url = urlsplit(origin)
    assert url.scheme == "http" and url.hostname == "127.0.0.1" and url.port and not url.path
    secretary_key = os.environ["REVENUE_E2E_SECRETARY_TOKEN"]
    owner_key = os.environ["REVENUE_E2E_OWNER_TOKEN"]
    sales_key = os.environ["REVENUE_E2E_SALES_TOKEN"]
    receipt_key = os.environ["REVENUE_E2E_DOT_RECEIPT_TOKEN"]
    offer_id = os.environ["REVENUE_E2E_OFFER_ID"]
    settings = Settings(
        database_url=qa_url, telegram_owner_id=71, test_chat_ids="101,102,103,104",
        qwen_base_url="https://synthetic.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
        silence_seconds=2, series_seconds=6, qwen_input_tokens=16000,
        revenue_enabled=True, revenue_origin=origin, revenue_token=SecretStr(secretary_key),
        enable_network=False,
    )
    store = Store(settings)
    store.initialize()
    clock, telegram, model = ManualClock(), LocalTelegram(), LocalQwen(offer_id)
    runtime = Runtime(store, telegram, model, clock=clock)
    path = "/api/traffic/v1/engagement"

    async def drain():
        for _ in range(30):
            if not await runtime.revenue_once():
                return
        pytest.fail("Secretary did not drain the synthetic outbox")

    async def update(message):
        cursor = store.cursor(clock())[1] or 1
        telegram.pending.append(Envelope(cursor, message))
        assert await runtime.poll_once() == 1
        await drain()

    async def client_message(message_id, body, author="client", changed=None, chat=101):
        await update(incoming(message_id, body, chat=chat, at=clock(), author=author, changed=changed))

    async def foreign_echo(message_id, body, chat=101):
        envelope = normalize(Update.model_validate({
            "update_id": 42, "business_message": {
                "message_id": message_id, "date": int(clock().timestamp()), "business_connection_id": FRESH.id,
                "chat": {"id": chat, "type": "private"}, "text": body,
                "from": {"id": 71, "is_bot": False, "first_name": "Synthetic"},
                "sender_business_bot": {"id": 701, "is_bot": True, "first_name": "Synthetic Bot"},
            },
        }), 71, 700)
        assert envelope.event.author == "other_bot" and envelope.event.shared_outbound
        await update(envelope.event)

    async def shared_case(client, key=secretary_key, status=200, telegram_id="101"):
        result = await client.get(path, params={"view": "case", "telegramId": telegram_id},
                                  headers={"Authorization": f"Bearer {key}"})
        assert result.status_code == status
        return result.json()

    async def actor_command(client, key, action, telegram_id="101", **fields):
        result = await client.post(path, headers={"Authorization": f"Bearer {key}"},
                                   json={"action": action, "telegramId": telegram_id,
                                         "commandId": str(uuid4()), **fields})
        return result.status_code, result.json()

    async def sales_cli(*args, payload=None, exit_status=0):
        keep = {"path", "systemroot", "windir", "systemdrive", "temp", "tmp", "userprofile", "appdata", "localappdata"}
        env = {key: value for key, value in os.environ.items() if key.casefold() in keep}
        env.update(REVENUE_ENGAGEMENT_ORIGIN=origin, REVENUE_ENGAGEMENT_TOKEN=sales_key)
        proc = await asyncio.create_subprocess_exec(
            os.environ["REVENUE_E2E_NODE"], os.environ["REVENUE_E2E_CLI"], *args, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        raw = json.dumps(payload).encode("utf-8") if payload is not None else None
        out, err = await asyncio.wait_for(proc.communicate(raw), 15)
        assert proc.returncode == exit_status, err.decode("utf-8", errors="replace")
        return json.loads(out)

    try:
        store.sync_connection(FRESH, clock())
        store.set_model_ready(True, clock())
        save(store, command("/start"), at=clock())
        save(store, command("/mode APPROVAL"), at=clock())
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=8) as client:
            await client_message(1, "/consent qwen message_text 30d")
            await client_message(2, "Меня интересует обучение.")
            opened = await shared_case(client)
            assert opened["lastInboundAt"] and opened["permissionAt"] is None
            assert opened["dialogueOwner"] == "secretary" and opened["secretaryAllowed"]
            clock.advance()
            assert await runtime.generation_once()
            await drain()
            qualified = await shared_case(client)
            assert qualified["offerId"] == offer_id
            assert qualified["direction"] == "education"
            assert qualified["offer"]["priceText"] == "100 условных единиц"
            assert {"offerId": offer_id, "title": "Синтетический курс Revenue",
                    "expertName": qualified["offer"]["expertName"]} in model.policies[-1]["revenue_offers"]

            draft = rows(store, Draft)[-1]
            assert draft.state == "proposed", draft.reason
            approve(store, draft.id, at=clock())
            assert await runtime.send_once()
            pending = await shared_case(client)
            status, owner_claim = await actor_command(client, owner_key, "takeover", expectedRevision=pending["revision"])
            assert status == 200
            status, owner_settlement = await actor_command(
                client, owner_key, "settle_reply", reservationId=pending["replyState"]["reservationId"],
                outcome="sent", providerMessageId="9001",
            )
            assert status == 200 and owner_settlement["revision"] == owner_claim["revision"] + 1
            status, _ = await actor_command(client, owner_key, "release", expectedRevision=owner_settlement["revision"])
            assert status == 200
            await drain()
            settlement = next(item for item in rows(store, RevenueCommand) if item.action == "settle_reply")
            assert settlement.state == "applied"
            assert len(telegram.delivered) == 1
            assert not await runtime.send_once()
            sent = await shared_case(client)
            assert any(fact["action"] == "settle_reply" for fact in sent["history"])

            local_chat = rows(store, Draft)[-1].chat_id
            save(store, command(f"/followup-disclosed {local_chat}"), at=clock())
            save(store, command(f"/followup-disclosed {local_chat} confirm"), at=clock())
            clock.advance()
            await client_message(3, "/followup")
            contextual = await shared_case(client)
            assert contextual["status"] == "waiting" and contextual["followupReason"] == "education"
            clock.advance()
            await client_message(3, "Передумал.", changed=clock())
            edited = await shared_case(client)
            assert edited["status"] == "open" and edited["permissionAt"] is None
            assert edited["offerId"] == offer_id and edited["followupReason"] is None
            agreed = datetime.now(timezone.utc) + timedelta(seconds=17)
            agreed_text = agreed.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            clock.advance()
            await client_message(4, f"/followup {agreed_text}")
            waiting = await shared_case(client)
            assert waiting["permissionAt"] and waiting["followupReason"] == "agreed"
            assert waiting["status"] == "waiting"
            assert all(item["telegramId"] != "101" for item in (await sales_cli("queue"))["cases"])

            for _ in range(50):
                queue = (await sales_cli("queue"))["cases"]
                queued = next((item for item in queue if item["telegramId"] == "101"), None)
                if queued:
                    break
                await asyncio.sleep(0.4)
            else:
                pytest.fail("confirmed follow-up never reached the shared sales queue")
            claim = await sales_cli("command", payload={
                "commandId": str(uuid4()), "telegramId": "101", "action": "claim",
                "expectedRevision": queued["revision"],
            })
            assigned = await sales_cli("case", "101")
            assert assigned["offer"]["title"] == "Синтетический курс Revenue"
            assert assigned["direction"] == "education"
            assert any(item["action"] == "qualify" for item in assigned["history"])
            assert any(item["action"] == "schedule_followup" for item in assigned["history"])
            ready_at = datetime.fromisoformat(assigned["readyAt"].replace("Z", "+00:00"))
            assert ready_at == datetime.fromisoformat(agreed_text.replace("Z", "+00:00"))
            callback = ready_at.strftime("%d.%m.%Y %H:%M UTC")
            offer = assigned["offer"]
            # A synthetic operator composes the text from the case returned by the existing CLI.
            draft_for_owner = (
                f"Здравствуйте! Вы интересовались обучением, и мы договорились вернуться к разговору {callback}. "
                f"Сейчас доступен «{offer['title']}» за {offer['priceText']}. "
                "Какую тему вам важно разобрать в первую очередь?"
            )
            assert f"обучением, и мы договорились вернуться к разговору {callback}" in draft_for_owner
            assert "«Синтетический курс Revenue» за 100 условных единиц" in draft_for_owner
            proposal = await sales_cli("command", payload={
                "commandId": str(uuid4()), "telegramId": "101", "action": "propose",
                "expectedRevision": claim["revision"], "nextAction": "share_learning",
            })
            assert proposal["status"] == "applied"

            assert (await shared_case(client))["dialogueOwner"] == "secretary"
            receipt = {"expectedRevision": proposal["revision"],
                       "connectionFingerprint": connection_fingerprint(FRESH.id), "providerMessageId": "5"}
            assert (await actor_command(client, sales_key, "dot_receipt", **receipt))[0] == 403
            assert (await actor_command(client, receipt_key, "dot_receipt", **receipt))[0] == 200
            assert (await shared_case(client))["status"] == "contact_pending"
            clock.advance()
            await foreign_echo(5, draft_for_owner)
            assert (await shared_case(client))["dialogueOwner"] == "dot"
            assert not rows(store, Chat)[0].manual

            clock.advance()
            await client_message(6, "Возвращаюсь к обсуждению обучения")
            reopened = await shared_case(client)
            assert reopened["lastInboundMessageId"] == "6" and reopened["nextAction"] is None
            assert reopened["dialogueOwner"] == "dot" and not reopened["secretaryAllowed"]
            assert (await sales_cli("assigned"))["cases"][0]["telegramId"] == "101"
            clock.advance()
            # The inbound has been stored both locally and in Revenue. Qwen is still untouched.
            assert await runtime.generation_once()
            assert len(model.policies) == 1
            assert not await runtime.send_once()
            assert len(telegram.delivered) == 1

            clock.advance()
            await foreign_echo(7, draft_for_owner)
            held = await shared_case(client)
            assert held["status"] == "owner_hold" and held["dialogueOwner"] == "dot"
            assert held["history"][-1]["accountActivity"] == "unattributed"
            release, _ = await actor_command(client, owner_key, "release", expectedRevision=held["revision"])
            assert release == 200
            assert (await shared_case(client))["status"] == "open"
            assert rows(store, Chat)[0].manual
            save(store, command(f"/resume {local_chat}"), at=clock())
            assert not rows(store, Chat)[0].manual

            clock.advance()
            await update(Deletion(FRESH.id, 101, (2,)))
            erased_qualification = await shared_case(client)
            assert erased_qualification["direction"] is None and erased_qualification["offerId"] is None

            clock.advance()
            await client_message(8, "Не пишите мне.")
            stopped = await shared_case(client)
            assert stopped["status"] == "opted_out"
            await client_message(8, "Не пишите мне.")
            assert rows(store, Chat)[0].revenue_opted_out
            assert all(item["telegramId"] != "101" for item in (await sales_cli("queue"))["cases"])
            assert not await runtime.send_once()
            history = sorted((await shared_case(client))["history"], key=lambda item: item["revision"])
            chronology = [item["action"] for item in history]
            assert chronology.count("invalidate_evidence") == 2
            assert chronology.count("opt_out") == 1
            assert chronology[-2:] == ["opt_out", "inbound"]
            assert "schedule_followup" in chronology and "propose" in chronology
            assert chronology.count("account_activity") == 2
            assert len(telegram.delivered) == 1

            registered, _ = await actor_command(
                client, receipt_key, "dot_receipt", telegram_id="102", expectedRevision=0,
                connectionFingerprint=connection_fingerprint(FRESH.id), providerMessageId="1",
            )
            assert registered == 200
            clock.advance()
            await foreign_echo(1, "Синтетический первый контакт", chat=102)
            await client_message(2, "/consent qwen message_text 30d", chat=102)
            await client_message(3, "Меня интересует обучение.", chat=102)
            first_reply = await shared_case(client, telegram_id="102")
            assert first_reply["dialogueOwner"] == "dot" and first_reply["lastInboundMessageId"] == "3"
            clock.advance()
            assert await runtime.generation_once()
            assert len(model.policies) == 1
            assert not await runtime.send_once()
            assert len(telegram.delivered) == 1

            async def takeover_and_return(telegram_id):
                before = await shared_case(client, telegram_id=telegram_id)
                status, takeover = await actor_command(client, owner_key, "takeover", telegram_id=telegram_id,
                                                       expectedRevision=before["revision"])
                assert status == 200
                status, _ = await actor_command(client, owner_key, "release", telegram_id=telegram_id,
                                                expectedRevision=takeover["revision"])
                assert status == 200
                after = await shared_case(client, telegram_id=telegram_id)
                assert after["secretaryAllowed"] and after["lastInboundMessageId"] == before["lastInboundMessageId"]
                assert after["ownershipEpoch"] > before["ownershipEpoch"]

            await client_message(1, "/consent qwen message_text 30d", chat=103)
            await client_message(2, "Меня интересует обучение.", chat=103)
            clock.advance()
            complete = model.complete

            async def interrupted(evidence, policy):
                reply = await complete(evidence, policy)
                await takeover_and_return("103")
                return reply

            model.complete = interrupted
            assert await runtime.generation_once()
            draft = next(item for item in rows(store, Draft) if item.reason == "revenue_ownership_changed")
            assert draft.state == "stale"
            model.complete = complete

            await client_message(1, "/consent qwen message_text 30d", chat=104)
            await client_message(2, "Меня интересует обучение.", chat=104)
            clock.advance()
            assert await runtime.generation_once()
            await drain()
            chat = next(item for item in rows(store, Chat) if item.telegram_id == 104)
            draft = next(item for item in rows(store, Draft) if item.chat_id == chat.id)
            assert draft.state == "proposed"
            assert (await shared_case(client, telegram_id="104"))["ownershipEpoch"] == draft.revenue_ownership_epoch
            await takeover_and_return("104")
            approve(store, draft.id, at=clock())
            assert not await runtime.send_once()
            assert len(telegram.delivered) == 1
    finally:
        store.engine.dispose()
