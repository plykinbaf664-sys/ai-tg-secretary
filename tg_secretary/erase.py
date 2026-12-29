import hashlib
import hmac
import os
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, select, update

from .schema import Audit, Authorization, Card, Chat, Draft, Event, Fact, Lead, LinkCode, Message, MessageVersion, Part
from .store import log


class Erasures:
    """Authenticated encrypted ledger held outside the PostgreSQL backup lifecycle."""

    def __init__(self, settings):
        self.path = settings.erasure_register
        self.key = settings.erasure_key.get_secret_value().encode()
        self.cipher = Fernet(self.key)
        self.marks = set()
        self.file_signature = None
        self.reload()

    def reload(self):
        if not self.path.is_file():
            raise RuntimeError("erasure_register_missing")
        attributes = self.path.stat()
        signature = (attributes.st_dev, attributes.st_ino, attributes.st_size, attributes.st_mtime_ns)
        if signature == self.file_signature:
            return
        try:
            marks = {self.cipher.decrypt(line).decode("ascii") for line in self.path.read_bytes().splitlines()}
        except (InvalidToken, UnicodeError):
            raise RuntimeError("erasure_register_invalid") from None
        if "register-v1" not in marks or not self.marks <= marks:
            raise RuntimeError("erasure_register_invalid")
        self.marks, self.file_signature = marks, signature

    @classmethod
    def initialize(cls, settings):
        if settings.erasure_register is None:
            raise RuntimeError("erasure_register_missing")
        cipher = Fernet(settings.erasure_key.get_secret_value().encode())
        descriptor = os.open(settings.erasure_register, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(cipher.encrypt(b"register-v1") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        return cls(settings)

    def mark_chat(self, owner, connection, telegram_chat):
        return self.hash(f"chat:{owner}:{connection}:{telegram_chat}")

    def mark_lead(self, external_source_id):
        return self.hash(f"lead:{external_source_id}")

    def hash(self, value):
        return hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()

    def chat_blocked(self, owner, connection, telegram_chat):
        return "retired" in self.marks or self.mark_chat(owner, connection, telegram_chat) in self.marks

    def lead_blocked(self, external_source_id):
        return "retired" in self.marks or self.mark_lead(external_source_id) in self.marks

    def append(self, marks):
        new = set(marks) - self.marks
        if not new:
            return
        with self.path.open("ab") as stream:
            for mark in sorted(new):
                stream.write(self.cipher.encrypt(mark.encode()) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.reload()


def apply_marks(session, state, register, additional=()):
    marks = register.marks | set(additional)
    if "retired" in marks:
        state.retired, state.paused, state.mode = True, True, "OBSERVE"
        state.owner_chat = state.notify_chat = state.connection = state.notify_fingerprint = None
        state.qwen_fingerprint = None
        state.candidates = []
        state.policy = {}
        state.enabled = state.can_reply = state.qwen_ready = False
        for model in (Event, Card, Lead, Chat, Audit):
            session.execute(delete(model))
    else:
        for chat in session.scalars(select(Chat)).all():
            if register.mark_chat(chat.owner, chat.connection, chat.telegram_id) in marks:
                for lead in session.scalars(select(Lead).where(Lead.chat_id == chat.id)):
                    marks.add(register.mark_lead(lead.external_source_id))
                session.delete(chat)
        for lead in session.scalars(select(Lead)).all():
            if register.mark_lead(lead.external_source_id) in marks:
                session.delete(lead)
    register.append(marks)


def clean(store, now, *, chat_id=None, lead_id=None, retire=False, restore=False):
    register = store.removals
    if register is None:
        raise RuntimeError("erasure_register_required")
    with store.transaction() as (session, state):
        marks = ["retired"] if retire else []
        if chat_id:
            chat = session.get(Chat, chat_id)
            if not chat or chat.owner != state.owner:
                raise ValueError("chat_not_found")
            marks.append(register.mark_chat(chat.owner, chat.connection, chat.telegram_id))
        if lead_id:
            lead = session.get(Lead, lead_id)
            if not lead:
                raise ValueError("lead_not_found")
            marks.append(register.mark_lead(lead.external_source_id))
            if lead.chat_id:
                chat = session.get(Chat, lead.chat_id)
                marks.append(register.mark_chat(chat.owner, chat.connection, chat.telegram_id))
        apply_marks(session, state, register, marks)
        if restore:
            from .schema import RevenueCommand

            session.execute(delete(RevenueCommand))
            state.paused, state.mode, state.qwen_ready = True, "OBSERVE", False
            state.qwen_fingerprint = state.notify_fingerprint = state.notify_chat = None
            session.execute(delete(Authorization))
            store.invalidate_all(session, state)
            session.execute(update(Draft).where(Draft.state == "sending").values(state="unknown"))
            session.execute(update(Draft).where(Draft.owner_delivery == "sending").values(owner_delivery="unknown"))
            session.execute(update(Draft).where(Draft.owner_delivery.in_(("queued", "retry")))
                            .values(owner_delivery="stale"))
            session.execute(update(Part).where(Part.state == "sending").values(state="unknown"))
            session.execute(update(Part).where(Part.state.in_(("queued", "retry"))).values(state="stale"))
        if not state.retired:
            log(session, now, "restore_barrier" if restore else "erasure_applied")


def purge(store, now):
    from .schema import RevenueCommand

    cutoff = now - timedelta(days=store.settings.retention_days)
    with store.transaction() as (session, state):
        if state.retired:
            return
        old = session.execute(select(Message.chat_id, Message.id).where(Message.sent < cutoff)).all()
        for chat_id in {item[0] for item in old}:
            chat = session.get(Chat, chat_id)
            ids = {item[1] for item in old if item[0] == chat_id}
            store.invalidate_chat(session, chat, close=True)
            store.invalidate_evidence(session, chat, ids)
            purge_derivatives(session, chat_id)
            session.execute(delete(MessageVersion).where(MessageVersion.chat_id == chat_id,
                                                         MessageVersion.message_id.in_(ids)))
        session.execute(delete(Message).where(Message.sent < cutoff))
        session.execute(delete(MessageVersion).where(MessageVersion.recorded < cutoff))
        session.execute(delete(Event).where(Event.recorded < cutoff))
        session.execute(delete(Draft).where(Draft.created < cutoff))
        session.execute(delete(RevenueCommand).where(RevenueCommand.created < cutoff))
        session.execute(delete(Card).where(Card.created < cutoff))
        session.execute(delete(Fact).where((Fact.created < cutoff) | Fact.invalid))
        for lead in session.scalars(select(Lead).where(Lead.created < cutoff)).all():
            if lead.chat_id:
                chat = session.get(Chat, lead.chat_id)
                store.invalidate_chat(session, chat, close=True)
                session.execute(delete(Fact).where(Fact.chat_id == chat.id))
                purge_derivatives(session, chat.id)
            session.delete(lead)
        session.execute(delete(LinkCode).where(LinkCode.expires <= now))
        session.execute(delete(Authorization).where(Authorization.expires <= now))
        session.execute(delete(Audit).where(Audit.at < now - timedelta(days=store.settings.audit_retention_days)))
        log(session, now, "retention_applied")


def purge_derivatives(session, chat_id):
    # The rendered card and generated prose can paraphrase the expired source.
    # Keep only draft status and accounting, including outstanding provider outcomes.
    session.execute(delete(Card).where(Card.chat_id == chat_id))
    session.execute(update(Draft).where(Draft.chat_id == chat_id).values(
        evidence=[], decision=None, text=None, approved_hash=None,
    ))
