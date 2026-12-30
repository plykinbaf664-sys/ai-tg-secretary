import asyncio
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import timedelta

from aiohttp import web
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .handoff import PATH, threads_handler
from .erase import purge
from .revenue import Revenue, REVISION_ACTIONS, command, finish_command, next_command, prepare_command, secretary_owns
from .schema import Audit, Draft, Part
from .telegram import Outcome, OwnerCommand, PollingConflict, PollingFailure, utc_now
from .work import (
    begin_generation, begin_notification, begin_send, finish_generation, finish_notification, finish_send,
    generation_due, send_current, send_due, send_scope,
    begin_owner_proposal, finish_owner_proposal,
)


@dataclass
class State:
    database: str = "starting"
    polling: str = "offline"


class StorageUnavailable(PollingConflict):
    pass


class Runtime:
    def __init__(self, store, telegram=None, qwen=None, notify=None, clock=utc_now, *, storage_proof=None, revenue=None):
        self.store, self.telegram, self.qwen, self.notify = store, telegram, qwen, notify
        self.clock = clock
        self.gate = asyncio.Lock()
        self.state = State()
        self.storage_proof = storage_proof
        self.owner_replies = asyncio.Queue(maxsize=256)
        self.revenue = (revenue or Revenue(store.settings)) if store.settings.revenue_enabled else None
        self.revenue_gate = asyncio.Lock()

    def storage_ready(self):
        if not self.storage_proof:
            return False
        try:
            cluster = self.store.storage_cluster_identity()
        except SQLAlchemyError:
            return False
        return replace(self.storage_proof, cluster=cluster).valid(self.clock())

    def require_storage(self):
        if self.store.settings.enable_network and not self.storage_ready():
            raise StorageUnavailable("storage_proof_unverified")

    async def poll_once(self):
        self.require_storage()
        cursor = self.store.cursor(self.clock(), polling=True)
        if cursor is None:
            raise PollingConflict("retired")
        batch = await self.telegram.updates(None if cursor[2] else cursor[1])
        connections = {}
        confirmations = {}
        with self.store.transaction() as (_, state):
            for envelope in batch:
                command = envelope.event
                if (isinstance(command, OwnerCommand) and command.callback and command.owner == state.owner
                        and command.chat == state.owner_chat and command.text.startswith("/connect ")):
                    value = command.text.partition(" ")[2]
                    if value in state.candidates:
                        confirmations[value] = None
        for connection in confirmations:
            self.require_storage()
            connections[connection] = await self.telegram.connection(connection)
        async with self.gate:
            self.require_storage()
            replies = self.store.save_batch(cursor, batch, self.clock(), connections)
        for reply in replies:
            if not self.owner_replies.full():
                self.owner_replies.put_nowait(reply)
        return len(batch)

    async def deliver_owner_once(self):
        reply = await self.owner_replies.get()
        try:
            async with self.gate:
                self.require_storage()
                current = self.store.owner_reply_current(reply, self.clock())
            if current:
                await self.telegram.owner_reply(reply)
            return current
        except (StorageUnavailable, SQLAlchemyError):
            return False
        finally:
            self.owner_replies.task_done()

    async def deliver_owner(self):
        while True:
            await self.deliver_owner_once()

    async def generation_once(self):
        self.require_storage()
        candidate = generation_due(self.store, self.clock())
        if not candidate:
            return False
        chat, connection, telegram_id = candidate
        case = catalogue = None
        if self.revenue:
            fresh, catalogue = await asyncio.gather(self.telegram.connection(connection), self.revenue.catalogue())
            case = await self.revenue.case(telegram_id)
        else:
            fresh = await self.telegram.connection(connection)
        async with self.gate:
            self.require_storage()
            generation = begin_generation(self.store, chat, fresh, self.clock(), catalogue=catalogue, case=case)
        if generation:
            completion = await self.qwen.complete(generation.evidence, generation.policy)
            current_catalogue = current_case = None
            if self.revenue:
                current_case, current_catalogue = await asyncio.gather(
                    self.revenue.case(telegram_id), self.revenue.catalogue())
            async with self.gate:
                finish_generation(self.store, generation, completion, self.clock(),
                                  catalogue=current_catalogue, case=current_case)
        return True

    async def send_once(self):
        self.require_storage()
        candidate = send_due(self.store, self.clock())
        if not candidate:
            return False
        draft, connection = candidate
        fresh = await self.telegram.connection(connection)
        reservation = await self.reply_request(draft) if self.revenue else None
        async with self.gate:
            self.require_storage()
            target = begin_send(self.store, draft, fresh, self.clock(), reservation=reservation)
            if target is None:
                return False
        if reservation is not None:
            status, result = await self.revenue.post(reservation)
            reserved = (status == 200 and result and result.get("status") == "reserved"
                        and result.get("reservationId") == reservation["commandId"])
            shared_current = False
            if reserved:
                case = await self.revenue.case(reservation["telegramId"])
                if case and isinstance(case.get("replyState"), dict):
                    shared_current = (case.get("status") == "reply_pending"
                                      and case.get("revision") == result.get("revision")
                                      and case.get("dialogueOwner") == "secretary"
                                      and case.get("ownershipEpoch") == reservation["ownershipEpoch"]
                                      and case.get("lastInboundMessageId") == reservation["messageId"]
                                      and case["replyState"].get("status") == "reserved"
                                      and case["replyState"].get("reservationId") == reservation["commandId"])
            async with self.gate:
                if not reserved:
                    ambiguous = (status is None or status == 200 or
                                 bool(result and result.get("status") == "reservation_replayed"))
                    outcome = Outcome("unknown" if ambiguous else "failed", "revenue_reply_not_admitted")
                    finish_send(self.store, draft, outcome, self.clock(), reservation=reservation, settle=ambiguous)
                    return False
                if not shared_current or not send_current(self.store, draft, target, fresh, self.clock()) or (
                    self.store.settings.enable_network and not self.storage_ready()
                ):
                    outcome = Outcome("failed", "send_not_authorized")
                    finish_send(self.store, draft, outcome, self.clock(), reservation=reservation, settle=True)
                    return False
        outcome = await safe_send(self.telegram, target)
        async with self.gate:
            finish_send(self.store, draft, outcome, self.clock(), reservation=reservation, settle=True)
        return True

    async def reply_request(self, draft):
        scope = send_scope(self.store, draft)
        if scope is None:
            return None
        telegram_id, ownership_epoch = scope
        case, catalogue = await asyncio.gather(self.revenue.case(telegram_id), self.revenue.catalogue())
        if (not secretary_owns(case) or not catalogue or not case.get("lastInboundMessageId")
                or case["ownershipEpoch"] != ownership_epoch):
            return None
        return command("reserve_reply", telegram_id, expectedRevision=case["revision"], ownershipEpoch=ownership_epoch,
                       messageId=case["lastInboundMessageId"], catalogueVersion=catalogue.version)

    async def revenue_once(self):
        if not self.revenue:
            return False
        async with self.revenue_gate:
            self.require_storage()
            event = next_command(self.store, self.clock())
            if not event:
                return False
            case = catalogue = None
            if event.action in REVISION_ACTIONS:
                if "expectedRevision" not in event.payload:
                    case = await self.revenue.case(event.payload["telegramId"])
                if event.catalogue_version:
                    catalogue = await self.revenue.catalogue()
            async with self.gate:
                self.require_storage()
                payload = prepare_command(self.store, event, self.clock(), case, catalogue)
            if payload is not None:
                status, value = await self.revenue.post(payload)
                finish_command(self.store, event.sequence, self.clock(), status, value)
            return True

    async def notify_once(self):
        async with self.gate:
            self.require_storage()
            dispatch = begin_notification(self.store, self.clock())
            if not dispatch:
                return False
            key, target = dispatch
        outcome = await safe_send(self.notify, target)
        async with self.gate:
            finish_notification(self.store, key, outcome, self.clock())
        return True

    async def propose_once(self):
        async with self.gate:
            self.require_storage()
            proposal = begin_owner_proposal(self.store, self.clock())
            if not proposal:
                return False
            draft_id, target = proposal
        outcome = await safe_send(self.telegram, target)
        async with self.gate:
            finish_owner_proposal(self.store, draft_id, outcome, self.clock())
        return True

    async def poll(self, instance):
        from sqlalchemy import text

        needs_check = True
        while True:
            # Loss of the lock connection stops polling and workers via task failure.
            instance.execute(text("SELECT 1"))
            try:
                self.require_storage()
                if needs_check:
                    with self.store.transaction() as (_, state):
                        connection = state.connection or self.store.settings.business_connection_id
                        if state.retired:
                            raise PollingConflict("retired")
                    await self.telegram.verify_polling()
                    if connection:
                        self.require_storage()
                        self.store.sync_connection(await self.telegram.connection(connection), self.clock())
                    needs_check = False
                await self.poll_once()
            except StorageUnavailable as error:
                if self.state.polling != str(error):
                    self.state.polling = str(error)
                    with suppress(SQLAlchemyError):
                        self.store.set_poll_status(str(error), self.clock())
                needs_check = True
                await asyncio.sleep(2)
            except PollingConflict as error:
                self.state.polling = str(error)
                with suppress(SQLAlchemyError):
                    self.store.set_poll_status(str(error), self.clock())
                return
            except PollingFailure as error:
                self.state.polling = str(error)
                with suppress(SQLAlchemyError):
                    self.store.set_poll_status(str(error), self.clock())
                needs_check = True
                await asyncio.sleep(2)
            except SQLAlchemyError:
                self.state.database, self.state.polling = "unavailable", "database_unavailable"
                await asyncio.sleep(2)
            else:
                self.state.database, self.state.polling = "ready", "polling"

    async def maintain(self):
        next_purge = self.clock() + timedelta(days=1)
        while True:
            if self.clock() >= next_purge:
                try:
                    async with self.gate:
                        purge(self.store, self.clock())
                    next_purge = self.clock() + timedelta(days=1)
                except SQLAlchemyError:
                    self.state.database, self.state.polling = "unavailable", "database_unavailable"
            await asyncio.sleep(30)

    async def work(self):
        while True:
            if self.store.settings.enable_network and not self.storage_ready():
                await asyncio.sleep(0.3)
                continue
            if self.state.polling == "polling":
                try:
                    await self.revenue_once()
                    await self.generation_once()
                    await self.propose_once()
                    await self.send_once()
                    if self.notify:
                        await self.notify_once()
                except SQLAlchemyError:
                    self.state.database, self.state.polling = "unavailable", "database_unavailable"
                except PollingConflict as error:
                    self.state.polling = str(error)
            elif self.notify and self.state.database == "ready" and self.state.polling not in {
                "database_unavailable", "storage_proof_unverified", "telegram_poll_conflict", "telegram_webhook_configured",
            }:
                try:
                    await self.notify_once()
                except SQLAlchemyError:
                    self.state.database = "unavailable"
                except PollingConflict as error:
                    self.state.polling = str(error)
            await asyncio.sleep(0.3)

    async def health(self, request):
        if request.path == "/health/live":
            return web.json_response({"process": "running"})
        try:
            migration = self.store.ready()
            with self.store.transaction() as (_, state):
                qwen = state.qwen_ready
                notification = self.store.notify_confirmed(state)
                polling = state.poll_state
        except SQLAlchemyError:
            return web.json_response({"database": "unavailable"}, status=503)
        storage = self.storage_ready()
        ready = migration and (not self.store.settings.enable_network or (storage and self.state.polling == "polling"))
        result = {"database": "ready", "migrations": migration, "polling": polling, "qwen": qwen,
                  "notification": notification, "queues": "ready" if ready else "paused", "storage_proof": storage}
        return web.json_response(result, status=200 if ready else 503)

    async def metrics(self, _request):
        lines = []
        try:
            with self.store.transaction() as (session, state):
                for model, name in ((Draft, "draft"), (Part, "card_part")):
                    for status, count in session.execute(select(model.state, func.count()).group_by(model.state)):
                        lines.append(f'tg_secretary_{name}_count{{state="{status}"}} {count}')
                for code, count in session.execute(select(Audit.code, func.count()).group_by(Audit.code)):
                    lines.append(f'tg_secretary_audit_count{{code="{code}"}} {count}')
                if state.poll_at:
                    lines.append(f"tg_secretary_poll_age_seconds {int((self.clock() - state.poll_at).total_seconds())}")
        except SQLAlchemyError:
            return web.Response(text="tg_secretary_db_available 0\n", status=503)
        return web.Response(text="tg_secretary_db_available 1\n" + "\n".join(lines) + "\n")

    def http_app(self):
        app = web.Application(client_max_size=self.store.settings.threads_body_bytes)
        app.router.add_get("/health/live", self.health)
        app.router.add_get("/health/ready", self.health)
        app.router.add_get("/metrics", self.metrics)
        app.router.add_post(PATH, threads_handler(self.store, self.gate, self.storage_ready))
        return app


async def safe_send(telegram, target):
    try:
        return await telegram.send(target)
    except (TimeoutError, OSError):
        return Outcome("unknown", "telegram_delivery_unknown")
