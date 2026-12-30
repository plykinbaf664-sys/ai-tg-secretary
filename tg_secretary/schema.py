from datetime import datetime

from sqlalchemy import (
    JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


time_type = DateTime(timezone=True)


class Control(Base):
    __tablename__ = "control"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner: Mapped[int] = mapped_column(BigInteger)
    owner_chat: Mapped[int | None] = mapped_column(BigInteger)
    notify_chat: Mapped[int | None] = mapped_column(BigInteger)
    notify_fingerprint: Mapped[str | None] = mapped_column(String(64))
    connection: Mapped[str | None] = mapped_column(Text)
    candidates: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    can_reply: Mapped[bool] = mapped_column(Boolean, default=False)
    mode: Mapped[str] = mapped_column(String(16), default="OBSERVE")
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    retired: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    policy: Mapped[dict] = mapped_column(JSON, default=dict)
    offset: Mapped[int | None] = mapped_column(BigInteger)
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    received_at: Mapped[datetime | None] = mapped_column(time_type)
    poll_at: Mapped[datetime | None] = mapped_column(time_type)
    poll_state: Mapped[str] = mapped_column(String(64), default="starting")
    qwen_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    qwen_fingerprint: Mapped[str | None] = mapped_column(String(64))


class Chat(Base):
    __tablename__ = "chats"
    __table_args__ = (UniqueConstraint("owner", "connection", "telegram_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner: Mapped[int] = mapped_column(BigInteger)
    connection: Mapped[str] = mapped_column(Text)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str | None] = mapped_column(Text)
    username: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=0)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    manual: Mapped[bool] = mapped_column(Boolean, default=False)
    last_incoming: Mapped[datetime | None] = mapped_column(time_type)
    batch_start: Mapped[datetime | None] = mapped_column(time_type)
    batch_due: Mapped[datetime | None] = mapped_column(time_type)
    batch_ids: Mapped[list] = mapped_column(JSON, default=list)
    seen: Mapped[bool] = mapped_column(Boolean, default=False)
    replied: Mapped[bool] = mapped_column(Boolean, default=False)
    revenue_opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    revenue_disclosed_at: Mapped[datetime | None] = mapped_column(time_type)


class RevenueCommand(Base):
    __tablename__ = "revenue_commands"
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    command_id: Mapped[str] = mapped_column(String(36), unique=True)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(24))
    payload: Mapped[dict] = mapped_column(JSON)
    source_message: Mapped[int | None] = mapped_column(BigInteger)
    depends_on: Mapped[str | None] = mapped_column(String(36))
    catalogue_version: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))
    created: Mapped[datetime] = mapped_column(time_type)
    due: Mapped[datetime] = mapped_column(time_type)


class Event(Base):
    __tablename__ = "events"
    epoch: Mapped[int] = mapped_column(Integer, primary_key=True)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[str | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    recorded: Mapped[datetime] = mapped_column(time_type, index=True)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("message_history", "chat_id", "sent", "id"),)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    sent: Mapped[datetime] = mapped_column(time_type)
    changed: Mapped[datetime | None] = mapped_column(time_type)
    author: Mapped[str] = mapped_column(String(16))
    text: Mapped[str | None] = mapped_column(Text)
    attachment: Mapped[str | None] = mapped_column(String(32))
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)


class MessageVersion(Base):
    __tablename__ = "message_versions"
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    recorded: Mapped[datetime] = mapped_column(time_type)
    author: Mapped[str] = mapped_column(String(16))
    text: Mapped[str | None] = mapped_column(Text)
    deleted: Mapped[bool] = mapped_column(Boolean)


class Authorization(Base):
    __tablename__ = "authorizations"
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    subject: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recipient: Mapped[str] = mapped_column(Text, primary_key=True)
    purpose: Mapped[str] = mapped_column(Text, primary_key=True)
    categories: Mapped[list] = mapped_column(JSON)
    proof: Mapped[str] = mapped_column(Text)
    granted: Mapped[datetime | None] = mapped_column(time_type)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger)
    expires: Mapped[datetime] = mapped_column(time_type)
    revoked: Mapped[datetime | None] = mapped_column(time_type)


class Draft(Base):
    __tablename__ = "drafts"
    __table_args__ = (UniqueConstraint("chat_id", "version"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(20), index=True)
    reason: Mapped[str | None] = mapped_column(String(64))
    evidence: Mapped[list] = mapped_column(JSON)
    decision: Mapped[dict | None] = mapped_column(JSON)
    text: Mapped[str | None] = mapped_column(Text)
    first: Mapped[bool] = mapped_column(Boolean)
    created: Mapped[datetime] = mapped_column(time_type)
    expires: Mapped[datetime] = mapped_column(time_type)
    due: Mapped[datetime] = mapped_column(time_type)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    attempt_at: Mapped[datetime | None] = mapped_column(time_type)
    provider_id: Mapped[int | None] = mapped_column(BigInteger)
    approved_hash: Mapped[str | None] = mapped_column(String(64))
    revenue_catalogue: Mapped[str | None] = mapped_column(String(64))
    revenue_ownership_epoch: Mapped[int | None] = mapped_column(Integer)
    owner_delivery: Mapped[str | None] = mapped_column(String(16))
    owner_due: Mapped[datetime | None] = mapped_column(time_type)
    owner_retries: Mapped[int] = mapped_column(Integer, default=0)


class Fact(Base):
    __tablename__ = "facts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[list] = mapped_column(JSON)
    created: Mapped[datetime] = mapped_column(time_type)
    invalid: Mapped[bool] = mapped_column(Boolean, default=False)


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    lead_source: Mapped[str] = mapped_column(String(32), default="threads_outreach")
    communication_channel: Mapped[str] = mapped_column(String(16), default="threads")
    source_confidence: Mapped[str] = mapped_column(String(32), default="verified_handoff")
    external_source_id: Mapped[str] = mapped_column(Text, unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    body_hash: Mapped[str] = mapped_column(String(64))
    created: Mapped[datetime] = mapped_column(time_type)
    chat_id: Mapped[str | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), unique=True)
    linked_telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)


class Receipt(Base):
    __tablename__ = "handoff_receipts"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    body_hash: Mapped[str] = mapped_column(String(64))
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)


class LinkCode(Base):
    __tablename__ = "link_codes"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    applicant: Mapped[str | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    confirmation: Mapped[str | None] = mapped_column(String(32), unique=True)
    expires: Mapped[datetime] = mapped_column(time_type)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)


class Card(Base):
    __tablename__ = "cards"
    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    chat_id: Mapped[str | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    lead_id: Mapped[str | None] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    created: Mapped[datetime] = mapped_column(time_type)
    kind: Mapped[str] = mapped_column(String(24))


class Part(Base):
    __tablename__ = "card_parts"
    card_id: Mapped[str] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), index=True)
    reason: Mapped[str | None] = mapped_column(String(64))
    due: Mapped[datetime] = mapped_column(time_type)
    attempted: Mapped[datetime | None] = mapped_column(time_type)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    provider_id: Mapped[int | None] = mapped_column(BigInteger)


class Budget(Base):
    __tablename__ = "budget"
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), primary_key=True)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(time_type, index=True)
    reserved: Mapped[int] = mapped_column(Integer)
    used: Mapped[int | None] = mapped_column(Integer)


class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(time_type, index=True)
    code: Mapped[str] = mapped_column(String(64), index=True)
