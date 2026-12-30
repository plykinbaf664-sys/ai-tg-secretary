from dataclasses import dataclass
from datetime import datetime, timezone
import re

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramConflictError, TelegramForbiddenError,
    TelegramRetryAfter, TelegramUnauthorizedError,
)
from aiogram.methods import (
    AnswerCallbackQuery, GetBusinessConnection, GetUpdates, GetWebhookInfo, SendMessage,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update


BUSINESS_UPDATES = [
    "business_connection", "business_message", "edited_business_message",
    "deleted_business_messages", "message", "callback_query",
]
MEDIA_FIELDS = (
    "animation", "audio", "document", "photo", "sticker", "story", "video", "video_note", "voice",
)
CODE_PATTERN = re.compile(r"TS1_[0-9a-zA-Z_-]{16,}")
LINK_COMMAND = re.compile(r"^\s*/link(?:@[A-Za-z0-9_]+)?(?:\s|$)", re.I)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Connection:
    id: str
    owner: int
    enabled: bool
    can_reply: bool


@dataclass(frozen=True)
class Business:
    connection: str
    chat: int
    message_id: int
    sent: datetime
    author: str
    text: str | None = None
    changed: datetime | None = None
    attachment: str | None = None
    name: str | None = None
    username: str | None = None
    plain_text: bool = True
    shared_outbound: bool = False


@dataclass(frozen=True)
class Deletion:
    connection: str
    chat: int
    ids: tuple[int, ...]


@dataclass(frozen=True)
class OwnerCommand:
    owner: int
    chat: int
    text: str
    callback: str | None = None
    callback_bot_id: int | None = None


@dataclass(frozen=True)
class ReplyScope:
    chats: tuple[tuple[str, int], ...] = ()
    leads: tuple[tuple[str, str | None], ...] = ()
    code: str | None = None
    revision: int | None = None


@dataclass(frozen=True)
class OwnerReply:
    chat: int
    text: str
    callback: str | None = None
    actions: tuple[tuple[str, str], ...] = ()
    scope: ReplyScope = ReplyScope()


@dataclass(frozen=True)
class Envelope:
    id: int
    event: Connection | Business | Deletion | OwnerCommand | None


@dataclass(frozen=True)
class Target:
    chat: int
    text: str
    connection: str | None = None
    actions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Outcome:
    state: str
    reason: str
    message_id: int | None = None
    retry_after: int | None = None


class PollingFailure(RuntimeError):
    pass


class PollingConflict(PollingFailure):
    pass


def connection_info(connection) -> Connection:
    return Connection(connection.id, connection.user.id, connection.is_enabled,
                      bool(connection.rights and connection.rights.can_reply))


def normalize(update: Update, owner: int, bot_id: int) -> Envelope:
    event = None
    if (message := update.message):
        sender = message.from_user
        if (message.chat.type == "private" and not message.business_connection_id
                and sender and sender.id == owner and message.text and message.text.startswith("/")):
            event = OwnerCommand(sender.id, message.chat.id, message.text)
    elif (callback := update.callback_query):
        message = callback.message
        if (callback.from_user.id == owner and isinstance(message, Message)
                and message.chat.type == "private" and not message.business_connection_id
                and message.from_user and message.from_user.id == bot_id and callback.data
                and callback.data.startswith(("/approve ", "/reject ", "/bind ", "/decline ", "/connect "))):
            event = OwnerCommand(owner, message.chat.id, callback.data, callback.id, bot_id)
    elif update.business_connection:
        candidate = connection_info(update.business_connection)
        if candidate.owner == owner:
            event = candidate
    elif (deleted := update.deleted_business_messages):
        if deleted.chat.type == "private":
            event = Deletion(deleted.business_connection_id, deleted.chat.id, tuple(deleted.message_ids))
    elif (message := update.business_message or update.edited_business_message):
        sender = message.from_user
        via = message.sender_business_bot
        if message.chat.type != "private" or not message.business_connection_id:
            return Envelope(update.update_id, None)
        if via:
            author = "secretary" if via.id == bot_id else "other_bot"
        elif sender and sender.id == bot_id:
            author = "secretary"
        elif sender and sender.id == owner:
            author = "owner"
        elif sender and not sender.is_bot and sender.id == message.chat.id:
            author = "client"
        else:
            author = "unknown"
        edited_at = None
        if update.edited_business_message:
            edited_at = datetime.fromtimestamp(message.edit_date, timezone.utc) if message.edit_date else message.date
        event = Business(
            message.business_connection_id, message.chat.id, message.message_id, message.date, author,
            message.text or message.caption,
            edited_at,
            next((field for field in MEDIA_FIELDS if getattr(message, field, None)), None),
            sender.full_name if sender and author == "client" else None,
            sender.username if sender and author == "client" else None,
            bool(message.text and not message.forward_origin and not message.is_automatic_forward),
            shared_outbound=bool(via or (sender and sender.id == owner)),
        )
    return Envelope(update.update_id, event)


class Telegram:
    def __init__(self, bot: Bot, owner: int):
        self.bot = bot
        self.owner = owner

    async def verify_polling(self):
        try:
            info = await self.bot(GetWebhookInfo(), request_timeout=8)
        except TelegramUnauthorizedError:
            raise PollingConflict("telegram_unauthorized") from None
        except TelegramAPIError:
            raise PollingFailure("telegram_webhook_check_failed") from None
        if info.url:
            raise PollingConflict("telegram_webhook_configured")

    async def updates(self, offset: int | None) -> list[Envelope]:
        try:
            updates = await self.bot(
                GetUpdates(offset=offset, timeout=15, limit=100, allowed_updates=BUSINESS_UPDATES),
                request_timeout=22,
            )
        except (TelegramConflictError, TelegramUnauthorizedError):
            raise PollingConflict("telegram_poll_conflict") from None
        except TelegramAPIError:
            raise PollingFailure("telegram_poll_unavailable") from None
        return [normalize(item, self.owner, self.bot.id) for item in updates]

    async def connection(self, connection_id: str) -> Connection | None:
        try:
            item = await self.bot(GetBusinessConnection(business_connection_id=connection_id), request_timeout=8)
        except TelegramAPIError:
            return None
        return connection_info(item)

    async def send(self, target: Target) -> Outcome:
        buttons = [[InlineKeyboardButton(text=label, callback_data=data)] for label, data in target.actions]
        try:
            result = await self.bot(SendMessage(
                chat_id=target.chat, business_connection_id=target.connection,
                text=target.text, allow_paid_broadcast=False,
                link_preview_options={"is_disabled": True},
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None,
            ), request_timeout=10)
        except TelegramRetryAfter as error:
            return Outcome("retry", "telegram_rate_limit", retry_after=error.retry_after)
        except (TelegramBadRequest, TelegramUnauthorizedError, TelegramForbiddenError):
            return Outcome("failed", "telegram_send_rejected")
        except TelegramAPIError:
            return Outcome("unknown", "telegram_delivery_unknown")
        return Outcome("sent", "telegram_delivered", result.message_id)

    async def owner_reply(self, reply: OwnerReply) -> None:
        buttons = [[InlineKeyboardButton(text=label, callback_data=data)] for label, data in reply.actions]
        try:
            await self.bot(SendMessage(chat_id=reply.chat, text=reply.text,
                                       reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None,
                                       link_preview_options={"is_disabled": True}), request_timeout=8)
        except TelegramAPIError:
            pass
        if reply.callback:
            try:
                await self.bot(AnswerCallbackQuery(callback_query_id=reply.callback), request_timeout=5)
            except TelegramAPIError:
                pass
