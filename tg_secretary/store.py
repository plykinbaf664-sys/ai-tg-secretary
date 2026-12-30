from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import secrets

from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .context import facts_for, history, lead_for
from .policy import split_text
from .revenue import connection_fingerprint, enqueue as enqueue_revenue, received as revenue_received
from .schema import (Audit, Authorization, Budget, Card, Chat, Control, Draft, Event, Fact, Lead, LinkCode, Message,
                     MessageVersion, Part, RevenueCommand)
from .telegram import Business, CODE_PATTERN, Connection, Deletion, LINK_COMMAND, Outcome, OwnerCommand, OwnerReply, ReplyScope

PENDING = ("generating", "proposed", "queued", "retry")
AUTH_PURPOSE = "business_dialogue"
AUTH_CATEGORIES = ["message_text"]


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def new_id():
    return secrets.token_hex(12)


def log(session, now, code):
    session.add(Audit(at=now, code=code))


class Store:
    def __init__(self, settings, removals=None):
        self.settings = settings
        self.removals = removals
        self.applied_erasures = frozenset()
        self.engine = create_engine(
            settings.database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True,
            connect_args={"connect_timeout": 3, "options": "-c statement_timeout=5000 -c lock_timeout=4000"},
        )

    def ready(self):
        with self.engine.connect() as conn:
            return conn.scalar(text("SELECT version_num FROM alembic_version")) == "v1_revenue_ownership"

    def storage_cluster_identity(self):
        with self.engine.connect() as connection:
            return connection.scalar(text("SELECT secretary_evidence.cluster_id()"))

    def initialize(self):
        with Session(self.engine) as session, session.begin():
            session.execute(insert(Control).values(id=1, owner=self.settings.telegram_owner_id)
                            .on_conflict_do_nothing(index_elements=[Control.id]))
            if session.get(Control, 1).owner != self.settings.telegram_owner_id:
                raise RuntimeError("database_owner_mismatch")

    @contextmanager
    def transaction(self):
        applied = self.applied_erasures
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            state = session.get(Control, 1, with_for_update=True)
            if state is None or state.owner != self.settings.telegram_owner_id:
                raise RuntimeError("database_owner_mismatch")
            if self.removals is not None:
                from .erase import apply_marks
                self.removals.reload()
                if self.removals.marks != applied:
                    apply_marks(session, state, self.removals)
                    applied = frozenset(self.removals.marks)
                    session.flush()
            yield session, state
        self.applied_erasures = applied

    @contextmanager
    def instance(self):
        # A dedicated connection keeps the lock until the runtime stops.
        token = self.settings.business_bot_token.get_secret_value().partition(":")[0]
        key = int.from_bytes(sha256(f"telegram:{token or self.settings.telegram_owner_id}".encode()).digest()[:8],
                             "big", signed=True)
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if not conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
                raise RuntimeError("polling_instance_conflict")
            try:
                yield conn
            finally:
                if not conn.invalidated:
                    conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})

    def recover(self, now):
        from .work import queue_card

        with self.transaction() as (session, state):
            session.execute(update(Draft).where(Draft.state == "sending")
                            .values(state="unknown", reason="telegram_delivery_unknown"))
            session.execute(update(Part).where(Part.state == "sending")
                            .values(state="unknown", reason="telegram_delivery_unknown"))
            session.execute(update(Draft).where(Draft.owner_delivery == "sending").values(owner_delivery="unknown"))
            session.execute(update(RevenueCommand).where(RevenueCommand.state == "awaiting_outcome")
                            .values(state="queued", due=now))
            for draft in session.scalars(select(Draft).where(Draft.state == "generating")):
                draft.state = "failed"
                draft.reason = "generation_interrupted"
                queue_card(session, session.get(Chat, draft.chat_id), draft, now, kind="owner")
            state.poll_state = "starting"
            state.qwen_ready = state.qwen_ready and state.qwen_fingerprint == self.qwen_fingerprint()
            if not self.autonomous_allowed(state) and state.mode == "AUTONOMOUS":
                state.mode = "OBSERVE"
                self.invalidate_all(session, state)

    def autonomous_allowed(self, state):
        return (self.settings.auto_reply_enabled and self.settings.live_autonomous_approved
                and state.qwen_ready and state.enabled and bool(state.policy.get("approval_ref"))
                and bool(self.settings.allowed_chats) and not state.retired)

    @staticmethod
    def invalidate_all(session, state):
        state.revision += 1
        session.execute(update(Draft).where(Draft.state.in_(PENDING))
                        .values(state="stale", reason="policy_changed", approved_hash=None))
        session.execute(update(Chat).values(batch_start=None, batch_due=None, batch_ids=[]))

    @staticmethod
    def invalidate_chat(session, chat, close=False):
        chat.version += 1
        session.execute(update(Draft).where(Draft.chat_id == chat.id, Draft.state.in_(PENDING))
                        .values(state="stale", reason="chat_changed", approved_hash=None))
        if close:
            chat.batch_due = chat.batch_start = None
            chat.batch_ids = []

    def connection_update(self, session, state, connection, *, bind=False):
        if connection and connection.owner == state.owner and connection.id == state.connection:
            enabled, can_reply = connection.enabled, connection.can_reply
        elif bind and connection and connection.enabled and connection.owner == state.owner:
            self.invalidate_all(session, state)
            state.connection = connection.id
            enabled, can_reply = connection.enabled, connection.can_reply
        else:
            enabled = can_reply = False
        if (state.enabled, state.can_reply) != (enabled, can_reply):
            self.invalidate_all(session, state)
        state.enabled, state.can_reply = enabled, can_reply

    def status(self):
        with self.transaction() as (session, state):
            return self.status_text(session, state)

    def status_text(self, session, state):
        unknown = session.scalar(select(func.count()).select_from(Draft).where(Draft.state == "unknown"))
        delivery = session.execute(select(Part.state, Part.reason, func.count())
                                   .group_by(Part.state, Part.reason)).all()
        pauses = session.scalar(select(func.count()).select_from(Chat).where(Chat.paused | Chat.manual))
        return (
            f"Режим {state.mode}. Глобальная пауза: {state.paused}. Пауз чатов: {pauses}.\n"
            f"Business: {state.connection or 'не привязан'}, активен: {state.enabled}, can_reply: {state.can_reply}.\n"
            f"Кандидаты: {', '.join(state.candidates) or 'нет'}.\n"
            f"Polling: {state.poll_state}, последний успешный: {state.poll_at}. Qwen: {state.qwen_ready}.\n"
            f"Неопределённых исходов клиентских отправок: {unknown}. Карточки: {delivery}.\n"
            f"Назначение уведомлений проверено: {self.notify_confirmed(state)}."
        )

    def notify_confirmed(self, state):
        token = self.settings.notify_bot_token.get_secret_value()
        return (bool(token) and state.notify_chat == state.owner
                and state.notify_chat == self.settings.notify_chat_id
                and state.notify_fingerprint == digest(token))

    def cursor(self, now, *, polling=False):
        with self.transaction() as (_, state):
            if polling and state.retired:
                return None
            new_epoch = bool(state.received_at and now - state.received_at >= timedelta(days=7))
            return state.epoch, state.offset, new_epoch

    def save_batch(self, cursor, batch, now, connections=None):
        replies = []
        if len({item.id for item in batch}) != len(batch):
            batch = list({item.id: item for item in reversed(batch)}.values())[::-1]
        with self.transaction() as (session, state):
            if (state.epoch, state.offset) != cursor[:2]:
                raise RuntimeError("polling_cursor_changed")
            if state.retired:
                return []
            new_epoch = cursor[2]
            if batch and new_epoch:
                state.epoch += 1
                log(session, now, "possible_telegram_history_gap")
            for envelope in batch:
                if session.get(Event, (state.epoch, envelope.id)) is not None:
                    continue
                event = envelope.event
                kind, chat_id = "ignored", None
                if isinstance(event, Connection) and event.owner == state.owner:
                    kind = "connection"
                    candidates = [item for item in state.candidates if item != event.id]
                    if event.enabled:
                        candidates.append(event.id)
                    state.candidates = candidates[-20:]
                    if state.connection == event.id:
                        self.connection_update(session, state, event)
                elif isinstance(event, OwnerCommand):
                    reply = self.owner_command(session, state, event, now, connections or {})
                    if reply:
                        replies.extend(reply if isinstance(reply, list) else [reply])
                        kind = "owner_command"
                elif isinstance(event, (Business, Deletion)):
                    kind, chat_id, reply = self.business_event(session, state, event, now)
                    if reply:
                        replies.append(reply)
                session.add(Event(epoch=state.epoch, update_id=envelope.id, chat_id=chat_id, kind=kind, recorded=now))
            if batch:
                next_offset = max(item.id for item in batch) + 1
                state.offset = max(next_offset, state.offset or 0) if not new_epoch else next_offset
                state.received_at = now
            state.poll_at, state.poll_state = now, "polling"
        return replies

    def business_event(self, session, state, event, now):
        if (not state.enabled or event.connection != state.connection
                or event.chat not in self.settings.allowed_chats
                or self.removals and self.removals.chat_blocked(state.owner, event.connection, event.chat)):
            return "ignored", None, None
        chat = session.scalar(select(Chat).where(Chat.owner == state.owner, Chat.connection == event.connection,
                                                Chat.telegram_id == event.chat))
        if chat is None:
            chat = Chat(id=new_id(), owner=state.owner, connection=event.connection, telegram_id=event.chat)
            session.add(chat)
            session.flush()
        if isinstance(event, Deletion):
            self.delete_messages(session, chat, event, now)
            return "delete", chat.id, None
        if event.author == "client" and event.changed is None:
            chat.name = CODE_PATTERN.sub("[код скрыт]", event.name or "") or None
            chat.username = CODE_PATTERN.sub("[код скрыт]", event.username or "") or None
        message = session.get(Message, (chat.id, event.message_id))
        incoming = event.author == "client"
        known_client = message is not None and message.author == "client"
        raw = event.text or ""
        if (self.settings.revenue_enabled and incoming and event.changed is None and message is None
                and event.message_id > 0 and event.sent <= now
                and event.sent >= now - timedelta(days=self.settings.retention_days)
                and revenue_received(session, chat, event, now)):
            self.record_message(session, chat, replace(event, text=None), message, now, restricted=True)
            chat.last_incoming = max(filter(None, [chat.last_incoming, event.sent]))
            self.invalidate_chat(session, chat, close=True)
            return "revenue_command", chat.id, None
        if LINK_COMMAND.match(raw):
            if incoming and (message is None or not message.deleted):
                reply = self.present_code(session, state, chat, raw, now)
                self.record_message(session, chat, replace(event, text=None), message, now, restricted=True)
                return "link_attempt", chat.id, reply
            event = replace(event, text=None)
        elif event.text:
            event = replace(event, text=CODE_PATTERN.sub("[код скрыт]", event.text))
        if incoming and raw.strip().partition(" ")[0] in {"/consent", "/revoke", "/privacy"}:
            if event.changed is None and message is None:
                self.client_authorization(session, chat, raw, event.message_id, now)
            if message is None:
                self.record_message(session, chat, replace(event, text=None), message, now, restricted=True)
            return "privacy_command", chat.id, None
        known = session.scalar(select(Draft).where(Draft.chat_id == chat.id, Draft.provider_id == event.message_id))
        if known and event.author != "client":
            event = replace(event, author="secretary")
        elif event.author in {"owner", "secretary"} and self.reconcile(session, chat, event):
            event = replace(event, author="secretary")
        account_echo = (self.settings.revenue_enabled and event.author != "secretary"
                        and (event.shared_outbound or event.author == "owner"))
        if account_echo:
            event = replace(event, author="unknown")
        if not self.record_message(session, chat, event, message, now):
            return "duplicate_message", chat.id, None
        if account_echo and message is None:
            self.invalidate_chat(session, chat, close=True)
            if event.message_id > 0:
                enqueue_revenue(session, chat, "account_activity", now, source=event.message_id,
                                connectionFingerprint=connection_fingerprint(event.connection),
                                providerMessageId=str(event.message_id))
        elif event.author == "owner" and event.changed is None:
            chat.manual = True
            self.invalidate_chat(session, chat, close=True)
            log(session, now, "manual_takeover")
        elif incoming and event.changed is None:
            if event.sent <= now:
                chat.last_incoming = max(filter(None, [chat.last_incoming, event.sent]))
            self.invalidate_chat(session, chat)
            if chat.batch_start is None:
                chat.batch_start = now
            chat.batch_due = min(chat.batch_start + timedelta(seconds=self.settings.series_seconds),
                                 now + timedelta(seconds=self.settings.silence_seconds))
            chat.batch_ids = [*chat.batch_ids, event.message_id]
        elif incoming and event.changed and message is not None:
            self.invalidate_evidence(session, chat, {event.message_id})
            if self.settings.revenue_enabled and known_client and event.message_id > 0:
                enqueue_revenue(session, chat, "invalidate_evidence", now, messageId=str(event.message_id))
            if message.author == "client":
                self.invalidate_chat(session, chat)
        elif event.changed:
            self.invalidate_evidence(session, chat, {event.message_id})
            self.invalidate_chat(session, chat)
        return "edit" if event.changed else "message", chat.id, None

    def record_message(self, session, chat, event, message, now, restricted=False):
        if message is not None:
            if message.deleted or not event.changed or (message.changed and message.changed >= event.changed):
                return False
            message.version += 1
            if restricted:
                self.invalidate_evidence(session, chat, {event.message_id})
                self.invalidate_chat(session, chat)
        else:
            message = Message(chat_id=chat.id, id=event.message_id, version=1, sent=event.sent, deleted=False)
            session.add(message)
        message.changed, message.author = event.changed, event.author
        message.text, message.attachment = event.text, event.attachment
        session.add(MessageVersion(chat_id=chat.id, message_id=event.message_id, version=message.version,
                                   recorded=now, author=event.author, text=event.text, deleted=False))
        session.flush()
        return True

    def delete_messages(self, session, chat, event, now):
        changed = set()
        for message_id in event.ids:
            message = session.get(Message, (chat.id, message_id))
            if message is None:
                message = Message(chat_id=chat.id, id=message_id, version=0, sent=now, author="unknown")
                session.add(message)
            if message.deleted:
                continue
            if self.settings.revenue_enabled and message.author == "client" and message_id > 0:
                enqueue_revenue(session, chat, "invalidate_evidence", now, messageId=str(message_id))
            message.version += 1
            message.deleted, message.text, message.attachment = True, None, None
            changed.add(message_id)
            session.add(MessageVersion(chat_id=chat.id, message_id=message_id, version=message.version,
                                       recorded=now, author=message.author, text=None, deleted=True))
        if changed:
            self.invalidate_evidence(session, chat, changed)
            self.invalidate_chat(session, chat)
            chat.batch_ids = [item for item in chat.batch_ids if item not in changed]

    @staticmethod
    def invalidate_evidence(session, chat, ids):
        prefixes = tuple(f"m:{item}:" for item in ids)
        for record in session.scalars(select(Fact).where(Fact.chat_id == chat.id, ~Fact.invalid)):
            if any(ref.startswith(prefixes) for ref in record.evidence):
                record.invalid = True
        # Undelivered snapshots with stale evidence should never leak the old text.
        session.execute(update(Part).where(
            Part.card_id.in_(select(Card.id).where(Card.chat_id == chat.id)),
            Part.state.in_(("queued", "retry")),
        ).values(state="stale", reason="evidence_changed"))

    @staticmethod
    def reconcile(session, chat, event):
        if event.changed or event.author not in {"owner", "secretary"} or not event.text:
            return False
        candidates = session.scalars(select(Draft).where(
            Draft.chat_id == chat.id, Draft.text == event.text, Draft.state.in_(("sending", "unknown", "sent")),
            Draft.provider_id.is_(None), Draft.attempt_at <= event.sent + timedelta(seconds=2),
            Draft.attempt_at >= event.sent - timedelta(minutes=2),
        )).all()
        if len(candidates) == 1 and event.author == "secretary":
            draft = candidates[0]
            draft.provider_id, draft.state, draft.reason = event.message_id, "sent", "telegram_reflected"
            chat.replied = True
            return True
        # Business sender metadata establishes a bot echo. Shared-account echoes require Revenue evidence.
        return event.author == "secretary"

    def client_authorization(self, session, chat, raw, message_id, now):
        recipient = self.settings.qwen_base_url
        key = (chat.id, chat.telegram_id, recipient, AUTH_PURPOSE)
        auth = session.get(Authorization, key)
        scopes = {"/consent qwen message_text 30d": AUTH_CATEGORIES,
                  "/consent qwen message_text,threads_context 30d": [*AUTH_CATEGORIES, "threads_context"]}
        if raw.strip() in scopes and recipient:
            categories = scopes[raw.strip()]
            if auth is None:
                auth = Authorization(chat_id=chat.id, subject=chat.telegram_id, recipient=recipient,
                                     purpose=AUTH_PURPOSE, categories=categories, proof="telegram_explicit_v1",
                                     expires=now + timedelta(days=30))
                session.add(auth)
            if auth.categories != categories:
                self.invalidate_chat(session, chat, close=True)
            auth.expires, auth.revoked, auth.categories = now + timedelta(days=30), None, categories
            auth.granted, auth.source_message_id = now, message_id
            log(session, now, "client_authorization_granted")
        elif raw.strip() == "/revoke":
            if auth:
                auth.revoked = now
            self.invalidate_chat(session, chat, close=True)
            log(session, now, "client_authorization_revoked")

    def authorized(self, session, chat, now, subject=None, category="message_text"):
        if not self.settings.qwen_base_url:
            return False
        auth = session.get(Authorization, (chat.id, subject or chat.telegram_id,
                                           self.settings.qwen_base_url, AUTH_PURPOSE))
        return bool(auth and auth.expires > now and auth.revoked is None
                    and category in auth.categories and auth.proof)

    def present_code(self, session, state, chat, raw, now):
        value = raw.strip().split(maxsplit=1)
        code = session.get(LinkCode, digest(value[1])) if len(value) == 2 else None
        if (not code or not CODE_PATTERN.fullmatch(value[1]) or code.closed or code.expires <= now
                or code.applicant is not None or not state.owner_chat
                or lead_for(session, chat.id) or session.get(Lead, code.lead_id).chat_id):
            log(session, now, "link_rejected")
            return None
        code.applicant, code.confirmation = chat.id, new_id()
        log(session, now, "link_presented")
        return OwnerReply(state.owner_chat, f"Подтвердите пару. Лид {code.lead_id}, чат {chat.id} ({chat.telegram_id}).",
                          actions=(("Связать", f"/bind {code.confirmation}"),
                                   ("Отклонить", f"/decline {code.confirmation}")),
                          scope=ReplyScope(chats=((chat.id, chat.version),), leads=((code.lead_id, None),),
                                           code=code.digest, revision=state.revision))

    def owner_reply_current(self, reply, now):
        from .admin import scoped_chat

        with self.transaction() as (session, state):
            if state.retired or state.owner_chat != reply.chat:
                return False
            scope = reply.scope
            if scope.revision is not None and state.revision != scope.revision:
                return False
            for chat_id, version in scope.chats:
                chat = scoped_chat(self, session, state, chat_id)
                if not chat or chat.version != version:
                    return False
            for lead_id, linked_chat_id in scope.leads:
                lead = session.get(Lead, lead_id)
                if not lead or lead.chat_id != linked_chat_id:
                    return False
            if scope.code:
                code = session.get(LinkCode, scope.code)
                if not code or code.closed or code.expires <= now:
                    return False
            return True

    def owner_command(self, session, state, command, now, connections):
        from .admin import handle
        return handle(self, session, state, command, now, connections)

    def set_poll_status(self, status, now):
        with self.transaction() as (session, state):
            state.poll_state = status
            log(session, now, status)

    def set_model_ready(self, ready, now):
        with self.transaction() as (session, state):
            state.qwen_ready = ready
            state.qwen_fingerprint = self.qwen_fingerprint() if ready else None
            if not ready:
                log(session, now, "qwen_preflight_failed")

    def sync_connection(self, connection, now):
        with self.transaction() as (session, state):
            if state.retired:
                return
            self.connection_update(session, state, connection, bind=not state.connection)
            if not state.enabled:
                log(session, now, "connection_unverified")

    def qwen_fingerprint(self):
        return digest(self.settings.qwen_base_url + "\n" + self.settings.qwen_api_key.get_secret_value())
