from datetime import timedelta
import secrets

from sqlalchemy import func, select, update

from .cards import reason_text, render_card
from .context import facts_for, history, lead_for
from .policy import split_text
from .schema import Audit, Budget, Chat, Draft, Lead, LinkCode, MessageVersion
from .store import digest, log
from .telegram import OwnerReply, ReplyScope


HELP = (
    "Личный интерфейс AI-секретаря\n/whoami /status /clients [страница] /context ID [страница]\n"
    "/pause [ID] /resume [ID] /mode [OBSERVE|APPROVAL|AUTONOMOUS] /report [дни]\n"
    "/connection [ID] — подтвердить соединение; /linkcode ID — выдать код лида."
)


def integer(value, default=1, maximum=100000):
    try:
        item = int(value)
        return item if 1 <= item <= maximum else default
    except (ValueError, TypeError):
        return default


def handle(store, session, state, command, now, connections):
    if command.owner != state.owner:
        return None
    parts = command.text.split()
    if not parts:
        return None
    verb, args = parts[0].partition("@")[0], parts[1:]
    if state.owner_chat is None:
        if verb != "/start" or command.callback:
            return None
        state.owner_chat = command.chat
        log(session, now, "owner_chat_bound")
    if command.chat != state.owner_chat:
        return None

    def reply(message, actions=(), *, scope=ReplyScope()):
        return OwnerReply(command.chat, message, command.callback, actions, scope)

    if verb == "/start":
        return reply(HELP)
    if verb == "/whoami":
        return reply(f"Владелец {state.owner}. Личный чат {state.owner_chat}.")
    if verb == "/status":
        return reply(store.status_text(session, state))
    if verb == "/connection":
        if len(args) != 1 or args[0] not in state.candidates:
            return reply("Активные кандидаты: " + (", ".join(state.candidates) or "нет"))
        if len(args[0]) > 50:
            return reply("Проверьте длину ID через локальную настройку.")
        return reply(f"Привязать соединение {args[0]}?", (("Подтвердить", f"/connect {args[0]}"),))
    if verb == "/connect" and command.callback and len(args) == 1:
        fresh = connections.get(args[0])
        if args[0] in state.candidates and fresh and fresh.id == args[0] and fresh.enabled and fresh.owner == state.owner:
            store.connection_update(session, state, fresh, bind=True)
            log(session, now, "connection_bound")
            return reply("Соединение подтверждено.")
        return reply("Соединение недоступно.")
    if verb == "/mode":
        if not args:
            return reply(f"Режим {state.mode}.")
        mode = args[0].upper()
        if mode not in {"OBSERVE", "APPROVAL", "AUTONOMOUS"}:
            return reply("Доступны OBSERVE, APPROVAL и AUTONOMOUS.")
        if mode == "AUTONOMOUS" and not store.autonomous_allowed(state):
            return reply("Для AUTONOMOUS нужны готовность и отдельный допуск.")
        if state.mode != mode:
            state.mode = mode
            store.invalidate_all(session, state)
            log(session, now, f"mode_{mode.lower()}")
        return reply(f"Режим {state.mode}.")
    if verb == "/report":
        days = integer(args[0], 7, 90) if args else 7
        since = now - timedelta(days=days)
        usage = session.execute(select(func.count(), func.coalesce(func.sum(func.coalesce(Budget.used, Budget.reserved)), 0))
                                .where(Budget.at >= since)).one()
        counters = session.execute(select(Audit.code, func.count()).where(Audit.at >= since)
                                   .group_by(Audit.code).order_by(func.count().desc()).limit(20)).all()
        return reply(f"За {days} дн. Вызовы и токены Qwen: {tuple(usage)}. События: {counters}.")
    if verb == "/clients":
        page = integer(args[0]) if args else 1
        clients = session.scalars(select(Chat).where(
            Chat.owner == state.owner, Chat.connection == state.connection,
            Chat.telegram_id.in_(store.settings.allowed_chats),
        ).order_by(Chat.last_incoming.desc().nullslast(), Chat.id).offset((page - 1) * 15).limit(15)).all()
        return reply(f"Клиенты, страница {page}\n" + "\n".join(
            f"{item.id} — {item.name or 'Имя неизвестно'}" for item in clients
        ) if clients else "На странице нет клиентов.", scope=ReplyScope(
            chats=tuple((item.id, item.version) for item in clients), revision=state.revision,
        ))
    if verb in {"/pause", "/resume"} and not args:
        paused = verb == "/pause"
        if state.paused != paused:
            state.paused = paused
            store.invalidate_all(session, state)
            log(session, now, "global_paused" if paused else "global_resumed")
        return reply("Глобальная пауза включена." if paused else "Глобальная пауза снята.")
    if verb in {"/approve", "/reject"} and command.callback and len(args) == 1:
        draft = session.get(Draft, args[0])
        if (not draft or draft.state != "proposed" or draft.expires <= now or not draft.text
                or draft.mode != "APPROVAL" or state.mode != "APPROVAL"
                or state.revision != draft.revision):
            return reply("Черновик устарел или уже обработан.")
        chat = scoped_chat(store, session, state, draft.chat_id)
        if (not chat or chat.version != draft.version or state.paused or chat.paused or chat.manual
                or not store.authorized(session, chat, now)):
            return reply("Подтверждение недоступно.")
        if verb == "/approve":
            draft.state, draft.approved_hash = "queued", digest(draft.text)
            log(session, now, "draft_approved")
            return reply("Утверждён точный текст текущей версии.")
        draft.state = "rejected"
        log(session, now, "draft_rejected")
        return reply("Черновик отклонён.")
    if verb == "/linkcode" and len(args) == 1:
        lead = session.get(Lead, args[0])
        if not lead or lead.chat_id:
            return reply("Непривязанный лид не найден.")
        session.execute(update(LinkCode).where(LinkCode.lead_id == lead.id, ~LinkCode.closed).values(closed=True))
        token = f"TS1_{secrets.token_urlsafe(24)}"
        session.add(LinkCode(digest=digest(token), lead_id=lead.id,
                             expires=now + timedelta(seconds=store.settings.code_seconds)))
        return reply(f"Передайте лиду команду и попросите отправить её в Business-чате до истечения срока.\n/link {token}",
                     scope=ReplyScope(leads=((lead.id, None),), code=digest(token), revision=state.revision))
    if verb in {"/bind", "/decline"} and command.callback and len(args) == 1:
        code = session.scalar(select(LinkCode).where(LinkCode.confirmation == args[0]))
        if not code or code.closed or code.expires <= now:
            return reply("Предложение истекло или закрыто.")
        code.closed = True
        if verb == "/decline":
            return reply("Привязка отклонена.")
        lead = session.get(Lead, code.lead_id)
        chat = scoped_chat(store, session, state, code.applicant)
        if not chat or not state.enabled or lead.chat_id or lead_for(session, chat.id):
            return reply("Пара больше недоступна.")
        lead.chat_id, lead.linked_telegram_chat_id = chat.id, chat.telegram_id
        lead.communication_channel = "telegram"
        store.invalidate_chat(session, chat, close=True)
        log(session, now, "lead_linked")
        return reply(f"Источник подтверждён. /context {chat.id}",
                     scope=ReplyScope(chats=((chat.id, chat.version),), leads=((lead.id, chat.id),),
                                      revision=state.revision))
    if store.settings.revenue_enabled and verb == "/followup-disclosed" and args and not command.callback:
        from .revenue import FOLLOWUP_DISCLOSURE

        chat = scoped_chat(store, session, state, args[0])
        if not chat or chat.revenue_opted_out or not state.enabled:
            return reply("Подтверждение недоступно.")
        if len(args) == 2 and args[1] == "confirm":
            chat.revenue_disclosed_at = now
            log(session, now, "revenue_disclosure_confirmed")
            return reply("Уведомление подтверждено.", scope=ReplyScope(chats=((chat.id, chat.version),)))
        return reply(
            f"{FOLLOWUP_DISCLOSURE}\n\nПосле уведомления клиента подтвердите командой "
            f"/followup-disclosed {chat.id} confirm.",
            scope=ReplyScope(chats=((chat.id, chat.version),)),
        )
    if verb in {"/pause", "/resume", "/context"} and args:
        chat = scoped_chat(store, session, state, args[0])
        if not chat:
            lead = session.get(Lead, args[0]) if verb == "/context" else None
            if lead and not lead.chat_id:
                return replies_for(render_card("new", lead.id, lead_values(lead)), command,
                                   scope=ReplyScope(leads=((lead.id, None),), revision=state.revision))
            return reply("Клиент не найден.")
        if verb == "/context":
            if len(args) > 1 and args[1] == "versions":
                return replies_for(version_page(session, chat, integer(args[2]) if len(args) > 2 else 1), command,
                                   scope=ReplyScope(chats=((chat.id, chat.version),), revision=state.revision))
            return chat_context(session, chat, command, integer(args[1]) if len(args) > 1 else None, now, state.revision)
        chat.paused = verb == "/pause"
        if chat.paused and store.settings.revenue_enabled:
            from .revenue import enqueue

            enqueue(session, chat, "owner_hold", now)
        if verb == "/resume":
            chat.manual = False
        store.invalidate_chat(session, chat, close=True)
        log(session, now, "chat_paused" if chat.paused else "chat_resumed")
        return reply(f"Пауза чата: {chat.paused}. Глобальная пауза: {state.paused}.")
    return reply("Используйте /start для списка команд.")


def scoped_chat(store, session, state, chat_id):
    chat = session.get(Chat, chat_id) if chat_id else None
    if (chat and chat.owner == state.owner and chat.connection == state.connection
            and chat.telegram_id in store.settings.allowed_chats):
        return chat
    return None


def lead_values(lead):
    data = lead.payload
    return {
        "source": "Threads outreach", "confidence": "Подтверждён доверенный отправитель",
        "channel": lead.communication_channel, "url": data.get("source_thread_url"),
        "username": data.get("threads_username"), "original_request": data.get("original_request"),
        "context": "\n".join(filter(None, [
            data.get("conversation_summary"), *data.get("source_conversation", []),
        ])),
        "intent": data.get("original_request"), "offer": data.get("offer"),
        "replies": data.get("replies"), "commitments": data.get("commitments"), "status": data.get("status"),
        "next_action": data.get("next_action") or "Проверить сведения и при необходимости выдать код привязки.",
        "answer": "Предварительная карточка Threads",
    }


def version_page(session, chat, page):
    items = session.scalars(select(MessageVersion).where(MessageVersion.chat_id == chat.id)
                            .order_by(MessageVersion.recorded.desc(), MessageVersion.message_id.desc(),
                                      MessageVersion.version.desc()).offset((page - 1) * 12).limit(12)).all()
    return "\n".join([
        f"Версии {chat.id}, страница {page}. Следующая /context {chat.id} versions {page + 1}",
        *(f"{item.recorded.isoformat()} m:{item.message_id}:{item.version} {item.author} — "
          f"{'[удалено]' if item.deleted else item.text or '[метаданные]'}" for item in items),
    ])


def replies_for(text, command, actions=(), *, scope=ReplyScope()):
    parts = split_text(text)
    return [OwnerReply(command.chat, part, command.callback if index == 0 else None,
                       actions if index == len(parts) - 1 else (), scope) for index, part in enumerate(parts)]


def chat_context(session, chat, command, page, now, revision):
    if page:
        lines = [f"История {chat.id}, страница {page}. Следующая /context {chat.id} {page + 1}"]
        for item in history(session, chat.id, page):
            value = "[удалено]" if item.deleted else item.text or f"[{item.attachment or 'метаданные'}]"
            lines.append(f"{item.sent.isoformat()} m:{item.id}:{item.version} {item.author} — {value}")
        return replies_for("\n".join(lines), command, scope=ReplyScope(chats=((chat.id, chat.version),),
                                                                        revision=revision))
    lead = lead_for(session, chat.id)
    values = lead_values(lead) if lead else {"source": "Неизвестный источник", "channel": "telegram"}
    values.update(facts_for(session, chat.id))
    draft = session.scalar(select(Draft).where(Draft.chat_id == chat.id).order_by(Draft.created.desc()).limit(1))
    values.update(name=chat.name, username=chat.username or values.get("username"), contact=f"Telegram {chat.telegram_id}")
    actions = ()
    if draft:
        values["answer"] = draft.text if draft.state in ("proposed", "queued", "sent", "unknown") else None
        if not values["answer"]:
            values["answer"] = reason_text(draft.reason or draft.state)
        if draft.state == "proposed" and draft.mode == "APPROVAL" and draft.expires > now:
            actions = (("Подтвердить", f"/approve {draft.id}"), ("Отклонить", f"/reject {draft.id}"))
    return replies_for(
        render_card("new", chat.id, values) + f"\nИстория /context {chat.id} 1\nВерсии /context {chat.id} versions 1",
        command, actions, scope=ReplyScope(chats=((chat.id, chat.version),),
                                           leads=((lead.id, chat.id),) if lead else (), revision=revision),
    )
