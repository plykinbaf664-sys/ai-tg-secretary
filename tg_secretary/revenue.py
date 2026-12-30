"""Revenue transport and structured, chat-scoped delivery records."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from uuid import UUID, uuid4

import httpx
from sqlalchemy import exists, select, update
from sqlalchemy.orm import aliased

from .schema import Chat, Message, RevenueCommand

PATH = "/api/traffic/v1/engagement"
VERSION_PATTERN = re.compile(r"[0-9a-f]{64}")
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
FOLLOWUP_DISCLOSURE = (
    "Если вы хотите получить одно повторное сообщение от нашей команды в Telegram, "
    "отправьте /followup и точное время UTC, например /followup 2030-01-01T09:00:00.000Z. "
    "Если точное время не важно, отправьте /followup. "
    "Ваш Telegram ID, время и статус обращения используются в Revenue для организации контакта. "
    "Отказаться можно командой /stop."
)
ACCEPTED = {"applied", "out_of_order", "already_opted_out", "already_settled", "already_recorded"}
REVISION_ACTIONS = {"qualify", "permission", "schedule_followup"}
PENDING = {"queued", "awaiting_outcome"}
EXPLICIT_OPT_OUT = {
    "/stop", "/unsubscribe", "не пишите мне", "больше не пишите", "больше не пишите мне",
    "не связывайтесь со мной", "больше не связывайтесь со мной",
}


def connection_fingerprint(connection):
    return sha256(connection.encode("utf-8")).hexdigest()


def secretary_owns(case):
    return bool(case and case.get("dialogueOwner") == "secretary" and case.get("secretaryAllowed") is True
                and type(case.get("ownershipEpoch")) is int and case["ownershipEpoch"] >= 0)


def utc_string(value):
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def followup_time(text, now):
    command, _, value = text.partition(" ")
    if command != "/followup" or not DATE_PATTERN.fullmatch(value):
        return None
    try:
        return value if datetime.fromisoformat(value[:-1] + "+00:00") > now else None
    except ValueError:
        return None


def command(action, telegram_id, **fields):
    return {"action": action, "telegramId": str(telegram_id), "commandId": str(uuid4()), **fields}


@dataclass(frozen=True)
class Catalogue:
    version: str
    offers: dict

    def policy(self, approved):
        # Revenue determines which offer is active. The local policy determines permitted wording.
        public_phrases = {offer[key] for offer in self.offers.values()
                          for key in ("description", "priceText", "ctaText") if offer.get(key)}
        return {**approved, "offers": {key: phrase for key, phrase in approved.get("offers", {}).items()
                                       if phrase in public_phrases},
                "revenue_offers": [{key: offer[key] for key in ("offerId", "title", "expertName")}
                                   for offer in self.offers.values()]}


class Revenue:
    def __init__(self, settings, http=None):
        self.url = settings.revenue_origin.rstrip("/") + PATH
        self.secret = settings.revenue_token
        self.timeout = settings.revenue_timeout_seconds
        self.http = http or httpx.AsyncClient(timeout=self.timeout, trust_env=False)

    async def request(self, method, **kwargs):
        try:
            return await asyncio.wait_for(self.read_response(method, **kwargs), self.timeout)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
            return None, None

    async def read_response(self, method, **kwargs):
        async with self.http.stream(
            method, self.url, headers={"Authorization": "Bearer " + self.secret.get_secret_value()},
            follow_redirects=False, **kwargs,
        ) as response:
            if response.status_code not in (200, 404, 409):
                return None, None
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=8192):
                body.extend(chunk)
                if len(body) > 256_000:
                    return None, None
            value = json.loads(body)
            return response.status_code, value if isinstance(value, dict) else None

    async def catalogue(self):
        status, value = await self.request("GET", params={"view": "catalogue"})
        if status != 200 or not value:
            return None
        version, offers = value.get("catalogueVersion"), value.get("offers")
        if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version) or not isinstance(offers, list):
            return None
        active = {}
        for offer in offers:
            if not isinstance(offer, dict) or not valid_offer(offer):
                return None
            offer_id = offer["offerId"]
            if offer_id in active:
                return None
            active[offer_id] = offer
        return Catalogue(version, active)

    async def case(self, telegram_id):
        status, value = await self.request("GET", params={"view": "case", "telegramId": str(telegram_id)})
        if (status == 200 and value and value.get("telegramId") == str(telegram_id)
                and type(value.get("revision")) is int and value["revision"] >= 0):
            return value
        return None

    async def post(self, payload):
        return await self.request("POST", json=payload)


def valid_offer(offer):
    try:
        if str(UUID(offer["offerId"])) != offer["offerId"]:
            return False
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    return (all(isinstance(offer.get(key), str) and 0 < len(offer[key]) <= 700 for key in ("title", "expertName"))
            and all(offer.get(key) is None or isinstance(offer[key], str)
                    for key in ("description", "priceText", "ctaText")))


def enqueue(session, chat, action, now, *, source=None, depends_on=None, version=None, state="queued", **fields):
    payload = command(action, chat.telegram_id, **fields)
    record = RevenueCommand(command_id=payload["commandId"], chat_id=chat.id, action=action, payload=payload,
                            source_message=source, depends_on=depends_on, catalogue_version=version,
                            state=state, created=now, due=now)
    session.add(record)
    return record


def received(session, chat, event, now):
    raw = event.text or ""
    refusal = event.plain_text and raw.strip().rstrip(".!?").casefold() in EXPLICIT_OPT_OUT
    if refusal:
        chat.revenue_opted_out = True
        session.execute(update(RevenueCommand).where(
            RevenueCommand.chat_id == chat.id, RevenueCommand.action.in_(REVISION_ACTIONS),
            RevenueCommand.state == "queued",
        ).values(state="rejected"))
        # Publish the hold first. Recording the inbound must not create an open revision before the hold.
        enqueue(session, chat, "opt_out", now, source=event.message_id)
    inbound = enqueue(session, chat, "inbound", now, source=event.message_id,
                      messageId=str(event.message_id), occurredAt=utc_string(event.sent))
    if refusal or not event.plain_text:
        return refusal
    if raw.partition(" ")[0] == "/followup":
        agreed = followup_time(raw, now)
        if ((agreed or raw == "/followup") and not chat.revenue_opted_out
                and chat.revenue_disclosed_at is not None and chat.revenue_disclosed_at <= event.sent):
            permission = enqueue(session, chat, "permission", now, source=event.message_id,
                                 depends_on=inbound.command_id)
            timing = {"reason": "agreed", "notBefore": agreed} if agreed else {}
            enqueue(session, chat, "schedule_followup", now, source=event.message_id,
                    depends_on=permission.command_id, **timing)
        return True
    return False


def latest_client(session, chat_id):
    return session.scalar(select(Message.id).where(
        Message.chat_id == chat_id, Message.author == "client", ~Message.deleted,
    ).order_by(Message.sent.desc(), Message.id.desc()).limit(1))


def has_pending(session, chat_id):
    return session.scalar(select(exists().where(
        RevenueCommand.chat_id == chat_id, RevenueCommand.state.in_(PENDING),
    )))


def next_command(store, now):
    prior = aliased(RevenueCommand)
    with store.transaction() as (session, state):
        if state.retired or not state.enabled:
            return None
        return session.scalar(select(RevenueCommand).join(Chat).where(
            Chat.connection == state.connection, Chat.telegram_id.in_(store.settings.allowed_chats),
            RevenueCommand.state == "queued", RevenueCommand.due <= now,
            ~exists().where(prior.chat_id == RevenueCommand.chat_id, prior.sequence < RevenueCommand.sequence,
                            prior.state.in_(PENDING)),
        ).order_by(RevenueCommand.sequence).limit(1))


def prepare_command(store, event, now, case=None, catalogue=None):
    with store.transaction() as (session, state):
        record = session.get(RevenueCommand, event.sequence)
        chat = session.get(Chat, event.chat_id)
        if (not record or record.state != "queued" or state.retired or not state.enabled or not chat
                or chat.connection != state.connection or chat.telegram_id not in store.settings.allowed_chats):
            return None
        if record.action not in REVISION_ACTIONS:
            return record.payload
        dependency = session.scalar(select(RevenueCommand).where(RevenueCommand.command_id == record.depends_on)) \
            if record.depends_on else None
        source = session.get(Message, (chat.id, record.source_message))
        if (chat.revenue_opted_out or not source or source.deleted or source.changed or source.author != "client"
                or record.depends_on and (not dependency or dependency.state != "applied")
                or latest_client(session, chat.id) != source.id
                or record.catalogue_version and catalogue and record.catalogue_version != catalogue.version):
            record.state = "rejected"
            return None
        if record.catalogue_version and catalogue is None:
            record.due = now + timedelta(seconds=5)
            return None
        if "expectedRevision" in record.payload:
            # Preserve exact replay after rechecking evidence. The shared API owns revision validation.
            return record.payload
        if case is None:
            record.due = now + timedelta(seconds=5)
            return None
        if case.get("lastInboundMessageId") != str(source.id):
            record.state = "rejected"
            return None
        payload = {**record.payload, "expectedRevision": case["revision"]}
        if record.action in {"qualify", "permission"}:
            payload["messageId"] = str(source.id)
        if record.action == "schedule_followup" and "reason" not in payload:
            direction = case.get("direction")
            if direction not in {"education", "consulting"}:
                record.state = "rejected"
                return None
            payload["reason"] = direction
        record.payload = payload
        return record.payload


def finish_command(store, sequence, now, status, value):
    from .store import Store, log

    with store.transaction() as (session, _):
        record = session.get(RevenueCommand, sequence)
        if not record or record.state != "queued":
            return
        if status == 200 and value and value.get("status") in ACCEPTED:
            record.state = "applied"
            if record.action == "account_activity" and value.get("accountActivity") == "unattributed":
                chat = session.get(Chat, record.chat_id)
                chat.manual = True
                Store.invalidate_chat(session, chat, close=True)
                log(session, now, "shared_account_activity_unattributed")
        elif status in (404, 409) and value:
            record.state = "rejected"
            log(session, now, "revenue_command_rejected")
        else:
            record.due = now + timedelta(seconds=5)
            log(session, now, "revenue_unavailable")
