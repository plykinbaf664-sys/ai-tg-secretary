from dataclasses import dataclass
from datetime import timedelta
import re

from sqlalchemy import func, select, update

from .admin import lead_values
from .cards import enqueue, reason_text, render_card
from .context import context_for, facts_for, lead_for
from .policy import checked_answer, local_risk, small_talk, supports_value, validate_decision
from .qwen import provider_messages, upper_bound
from .revenue import enqueue as enqueue_revenue, has_pending, latest_client, secretary_owns
from .schema import Audit, Budget, Card, Chat, Draft, Fact, Message, Part, RevenueCommand
from .store import digest, log, new_id
from .telegram import CODE_PATTERN, Outcome, Target


@dataclass(frozen=True)
class Generation:
    id: str
    connection: str
    evidence: list
    policy: dict
    catalogue: object = None


def queue_card(session, chat, draft, now, *, kind, text=None):
    lead = lead_for(session, chat.id)
    values = lead_values(lead) if lead else {"source": "Неизвестный источник", "channel": "telegram"}
    verified_facts = facts_for(session, chat.id)
    values.update(verified_facts)
    facts = verified_facts.get("facts", [])
    values.update(company=next((item for item in facts if re.search(r"компани|организац", item, re.I)), None),
                  needs=next((item for item in facts if re.search(r"потребност|запрос|цел[ьи]", item, re.I)), None),
                  objections=next((item for item in facts if re.search(r"возражен|сомнен", item, re.I)), None))
    first_message = session.scalar(select(Message).where(
        Message.chat_id == chat.id, Message.author == "client", ~Message.deleted, Message.text.is_not(None),
    ).order_by(Message.sent, Message.id).limit(1))
    decision = draft.decision or {}
    latest_reply = session.scalar(select(Message.text).where(
        Message.chat_id == chat.id, Message.author == "secretary", ~Message.deleted,
        Message.text.is_not(None),
    ).order_by(Message.sent.desc(), Message.id.desc()).limit(1))
    current = text or ""
    summary = (decision.get("context") or {}).get("summary")
    values.update(
        name=chat.name, username=chat.username or values.get("username"), contact=f"Telegram {chat.telegram_id}",
        original_request=values.get("original_request") or (first_message.text if first_message else None),
        intent=current or summary or values.get("intent"),
        context="\n".join(filter(None, [values.get("context"), current, summary])),
        reason=reason_text(draft.reason) if draft.reason else None,
        offer=values.get("offer") or latest_reply,
        replies=values.get("replies") or current,
        answer=draft.text or reason_text(draft.reason or "Нет черновика"),
        next_action="Откройте клиентский чат и ответьте вручную." if kind == "owner"
        else "Просмотрите контекст и при необходимости подтвердите актуальный черновик.",
        evidence=[f"{x['id']} {x['date']} {x['author']} — {x.get('text', '')}" for x in draft.evidence],
    )
    enqueue(session, f"{kind}:{draft.id}", kind, render_card(kind, chat.id, values, first=draft.first),
            now, chat_id=chat.id)
    chat.seen = True


def end_draft(session, chat, draft, now, reason, current):
    draft.state, draft.reason = "failed", reason
    queue_card(session, chat, draft, now, kind="owner", text=current)
    log(session, now, reason)


def generation_due(store, now):
    with store.transaction() as (session, state):
        if state.retired:
            return None
        chat = session.scalar(select(Chat).where(Chat.batch_due <= now, Chat.connection == state.connection)
                              .order_by(Chat.batch_due, Chat.id).limit(1))
        return (chat.id, chat.connection, chat.telegram_id) if chat else None


def begin_generation(store, candidate, fresh, now, *, catalogue=None, case=None):
    settings = store.settings
    with store.transaction() as (session, state):
        chat = session.get(Chat, candidate)
        if not chat or not chat.batch_due or chat.batch_due > now or state.retired or chat.connection != state.connection:
            return None
        if chat.telegram_id not in settings.allowed_chats:
            chat.batch_start = chat.batch_due = None
            chat.batch_ids = []
            return None
        if settings.revenue_enabled:
            if has_pending(session, chat.id) or case is None:
                chat.batch_due = now + timedelta(seconds=5)
                return None
            if (not secretary_owns(case) or chat.manual or chat.paused or state.paused
                    or case.get("lastInboundMessageId") != str(latest_client(session, chat.id))):
                chat.batch_start = chat.batch_due = None
                chat.batch_ids = []
                return None
        series = session.scalars(select(Message).where(
            Message.chat_id == chat.id, Message.id.in_(chat.batch_ids), ~Message.deleted, Message.author == "client",
        ).order_by(Message.sent, Message.id)).all()
        current = "\n".join(item.text or f"[{item.attachment or 'метаданные'}]" for item in series)
        policy = catalogue.policy(state.policy) if catalogue is not None else state.policy
        evidence = context_for(session, chat, include_owner=store.authorized(session, chat, now, subject=state.owner),
                               char_budget=max(1000, (settings.qwen_input_tokens - 3200) // 4))
        if (store.authorized(session, chat, now, category="threads_context")
                and store.authorized(session, chat, now, subject=state.owner, category="threads_context")):
            lead = lead_for(session, chat.id)
            if lead:
                for field in ("original_request", "conversation_summary", "offer", "commitments", "status"):
                    value = lead.payload.get(field)
                    if value:
                        evidence.append({"id": f"t:{lead.id}:{field}", "date": lead.created.isoformat(),
                                         "author": "threads", "text": ("\n".join(value) if isinstance(value, list)
                                                                       else value)[:400]})
        chat.batch_due = chat.batch_start = None
        chat.batch_ids = []
        if chat.revenue_opted_out or not series or (chat.seen and small_talk(current)):
            return None
        if session.scalar(select(Draft.id).where(Draft.chat_id == chat.id, Draft.version == chat.version)):
            return None
        draft = Draft(id=new_id(), chat_id=chat.id, version=chat.version, revision=state.revision,
                      mode=state.mode, state="generating", evidence=evidence, created=now,
                      expires=now + timedelta(seconds=settings.draft_seconds), due=now, first=not chat.seen,
                      revenue_catalogue=catalogue.version if catalogue is not None else None,
                      revenue_ownership_epoch=case["ownershipEpoch"] if settings.revenue_enabled else None)
        session.add(draft)
        session.flush()
        reason = local_risk(current)
        if (not reason and re.search(r"сколько стоит|какая цена|стоимость|прайс", current, re.I)
                and not any(key.endswith(":terms") for key in policy.get("offers", {}))):
            reason = "unverified_terms"
        if not reason and (not fresh or fresh.id != chat.connection or fresh.owner != state.owner
                           or not fresh.enabled or not state.enabled):
            reason = "connection_unverified"
        if not reason and not store.authorized(session, chat, now):
            reason = "consent_missing"
        if not reason and not state.qwen_ready:
            reason = "qwen_unavailable"
        if not reason and settings.revenue_enabled and catalogue is None:
            reason = "revenue_catalogue_unavailable"
        if not reason and any(not item.text for item in series):
            reason = "missing_context"
        selected = {item["id"]: item["text"] for item in evidence}
        if not reason and any(selected.get(f"m:{item.id}:{item.version}") != item.text for item in series):
            reason = "qwen_budget"
        # Client identifiers stay in PostgreSQL. Do not disclose IDs, usernames or dates from Threads.
        model_evidence = [
            {**item, "text": CODE_PATTERN.sub("[код скрыт]", re.sub(r"https?://\S+|@[a-zA-Z0-9_]{5,}",
                                                                     "[ссылка скрыта]", item["text"]))}
            for item in evidence
        ]
        messages = provider_messages(model_evidence, policy)
        reservation = upper_bound(messages) + settings.qwen_output_tokens
        if not reason and (upper_bound(messages) > settings.qwen_input_tokens
                           or not may_reserve(session, chat, reservation, settings, now)):
            reason = "qwen_budget"
        if reason:
            end_draft(session, chat, draft, now, reason, current)
            return None
        session.add(Budget(draft_id=draft.id, chat_id=chat.id, at=now, reserved=reservation))
        return Generation(draft.id, chat.connection, model_evidence, policy, catalogue)


def may_reserve(session, chat, reservation, settings, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    count, total = session.execute(select(
        func.count(), func.coalesce(func.sum(func.coalesce(Budget.used, Budget.reserved)), 0),
    ).where(Budget.at >= midnight)).one()
    chat_count = session.scalar(select(func.count()).select_from(Budget)
                                .where(Budget.chat_id == chat.id, Budget.at >= midnight))
    recent = session.scalar(select(func.count()).select_from(Budget)
                            .where(Budget.at >= now - timedelta(minutes=1)))
    return (total + reservation <= settings.qwen_daily_tokens and count < settings.qwen_daily_calls
            and chat_count < settings.qwen_chat_daily_calls and recent < settings.qwen_calls_per_minute)


def store_intelligence(session, chat, items, evidence, now):
    fragments = {item["id"]: item for item in evidence}
    for item in items:
        sources = [fragments[ref] for ref in item.evidence]
        directly_stated = all(source["author"] in {"client", "owner"} and not source.get("truncated") and supports_value(
            source["text"], item.topic, item.value
        ) for source in sources)
        status = "confirmed" if directly_stated and item.kind in {"fact", "commitment"} else "uncertain"
        kind = item.kind if directly_stated or item.kind == "recommendation" else "hypothesis"
        prior = session.scalars(select(Fact).where(
            Fact.chat_id == chat.id, func.lower(Fact.topic) == item.topic.casefold(), ~Fact.invalid,
        )).all()
        conflict = any(record.value.casefold() != item.value.casefold() for record in prior)
        if conflict:
            status = "uncertain"
            for record in prior:
                record.status = "uncertain"
        if any(record.value == item.value and record.evidence == item.evidence for record in prior):
            continue
        session.add(Fact(chat_id=chat.id, kind=kind, topic=item.topic, value=item.value,
                         status=status, evidence=item.evidence, created=now))


def finish_generation(store, generation, completion, now, *, catalogue=None, case=None):
    with store.transaction() as (session, state):
        draft = session.get(Draft, generation.id)
        if not draft:
            return
        budget = session.get(Budget, draft.id)
        if budget is not None and type(completion.used) is int and 0 <= completion.used <= budget.reserved:
            budget.used = completion.used
        chat = session.get(Chat, draft.chat_id)
        if (draft.state != "generating" or draft.version != chat.version or draft.revision != state.revision
                or not store.authorized(session, chat, now) or state.retired):
            if draft.state == "generating":
                draft.state, draft.reason = "stale", "authorization_or_snapshot_expired"
            return
        if store.settings.revenue_enabled and (
                not secretary_owns(case) or case["ownershipEpoch"] != draft.revenue_ownership_epoch
                or case.get("lastInboundMessageId") != str(latest_client(session, chat.id))
                or chat.manual or chat.paused or state.paused or chat.revenue_opted_out or has_pending(session, chat.id)):
            draft.state, draft.reason = "stale", "revenue_ownership_changed"
            return
        current = "\n".join(item["text"] for item in draft.evidence if item["text"])[:2500]
        if draft.expires <= now:
            end_draft(session, chat, draft, now, "qwen_result_expired", current)
            return
        if completion.reason or not completion.decision:
            end_draft(session, chat, draft, now, completion.reason or "qwen_invalid_format", current)
            return
        raw_decision = completion.decision.model_dump()
        if CODE_PATTERN.search(str(raw_decision)):
            end_draft(session, chat, draft, now, "answer_risk_rejected", current)
            return
        try:
            decision = validate_decision(raw_decision, {item["id"] for item in draft.evidence})
        except ValueError as error:
            end_draft(session, chat, draft, now, str(error), current)
            return
        draft.decision = raw_decision
        if decision.route == "escalate" or decision.safety.level != "low":
            end_draft(session, chat, draft, now, "model_risk", current)
            return
        if generation.catalogue is not None and (catalogue is None or catalogue.version != draft.revenue_catalogue):
            end_draft(session, chat, draft, now, "revenue_catalogue_changed", current)
            return
        try:
            qualification = revenue_qualification(decision, catalogue, draft.evidence)
        except ValueError:
            end_draft(session, chat, draft, now, "revenue_offer_unverified", current)
            return
        store_intelligence(session, chat, decision.client_intelligence, draft.evidence, now)
        if decision.route == "reply":
            try:
                proof = [item["text"] for item in draft.evidence
                         if item["id"] in decision.context.evidence and item["author"] == "client"
                         and not item.get("truncated")]
                offers = generation.policy.get("offers", {})
                proposed = checked_answer(decision.answer, offers, not chat.replied, evidence=proof,
                                          autonomous=state.mode == "AUTONOMOUS")
                if re.search(r"кто (?:вы|отвечает)|вы (?:бот|ии)", current, re.I) and "ИИ-помощник" not in proposed:
                    proposed = "Я ИИ-помощник. Если хотите, могу передать вопрос владельцу. " + proposed
            except ValueError as error:
                end_draft(session, chat, draft, now, str(error), current)
                return
            draft.text, draft.state = proposed, "proposed"
            if state.mode == "AUTONOMOUS" and store.autonomous_allowed(state):
                draft.state = "queued"
            elif state.mode == "APPROVAL" and state.owner_chat:
                draft.owner_delivery, draft.owner_due = "queued", now
        else:
            draft.state = "no_reply"
        if qualification and not (chat.manual or chat.paused or chat.revenue_opted_out or state.paused):
            source, direction, offer_id = qualification
            enqueue_revenue(session, chat, "qualify", now, source=source, version=draft.revenue_catalogue,
                            direction=direction, offerId=offer_id)
        queue_card(session, chat, draft, now, kind="new" if draft.first else "change", text=current)


def revenue_qualification(decision, catalogue, evidence):
    if catalogue is None:
        return None
    picks = [item for item in decision.client_intelligence if item.topic.casefold() == "revenue_offer"]
    if not picks:
        return None
    if len(picks) != 1 or picks[0].kind != "recommendation" or picks[0].value not in catalogue.offers:
        raise ValueError("unverified_offer")
    statements = {
        "меня интересует обучение": "education",
        "меня интересует консультация": "consulting",
        "меня интересуют обучение и консультация": "both",
    }
    matches = []
    for item in evidence:
        ref = item["id"]
        if ref not in picks[0].evidence or item["author"] != "client" or item.get("truncated"):
            continue
        direction = statements.get((item.get("text") or "").strip().rstrip(".").casefold())
        if direction and re.fullmatch(r"m:[1-9][0-9]*:1", ref):
            matches.append((int(ref.split(":")[1]), direction, picks[0].value))
    return matches[0] if len(matches) == 1 else None


def send_due(store, now):
    with store.transaction() as (session, state):
        if state.retired or state.paused:
            return None
        draft = session.scalar(select(Draft).where(Draft.state.in_(("queued", "retry")), Draft.due <= now)
                               .order_by(Draft.due, Draft.id).limit(1))
        if draft:
            chat = session.get(Chat, draft.chat_id)
            return draft.id, chat.connection
    return None


def dispatch_rate_limited(session, limit, now, *, notification=False):
    codes = ("notify_attempt",) if notification else ("business_send_attempt", "owner_proposal_attempt")
    count = session.scalar(select(func.count()).select_from(Audit)
                           .where(Audit.code.in_(codes), Audit.at > now - timedelta(minutes=1)))
    return count >= limit


def send_scope(store, candidate):
    with store.transaction() as (session, state):
        draft = session.get(Draft, candidate)
        chat = session.get(Chat, draft.chat_id) if draft else None
        if (chat and chat.connection == state.connection and chat.telegram_id in store.settings.allowed_chats
                and not chat.revenue_opted_out and not has_pending(session, chat.id)):
            return chat.telegram_id, draft.revenue_ownership_epoch
    return None


def send_block(store, session, state, draft, chat, fresh, now):
    if not fresh or fresh.id != chat.connection or fresh.owner != state.owner or not fresh.enabled or not fresh.can_reply:
        return "connection_unverified"
    if not chat.last_incoming or not timedelta(0) <= now - chat.last_incoming < timedelta(hours=24):
        return "outside_reply_window"
    if (state.retired or state.paused or chat.paused or chat.manual or chat.revenue_opted_out
            or not state.enabled or not state.can_reply or chat.connection != state.connection
            or chat.telegram_id not in store.settings.allowed_chats or draft.version != chat.version
            or draft.revision != state.revision or state.mode != draft.mode or draft.expires <= now
            or not draft.text or not store.authorized(session, chat, now)):
        return "send_not_authorized"
    if not ((state.mode == "APPROVAL" and digest(draft.text) == draft.approved_hash)
            or (state.mode == "AUTONOMOUS" and store.autonomous_allowed(state))):
        return "send_not_authorized"
    return None


def begin_send(store, candidate, fresh, now, *, reservation=None):
    with store.transaction() as (session, state):
        draft = session.get(Draft, candidate)
        if not draft or draft.state not in ("queued", "retry") or draft.due > now:
            return None
        chat = session.get(Chat, draft.chat_id)
        code = send_block(store, session, state, draft, chat, fresh, now)
        if not code and store.settings.revenue_enabled:
            if has_pending(session, chat.id):
                return None
            if (not reservation or reservation["telegramId"] != str(chat.telegram_id)
                    or reservation["catalogueVersion"] != draft.revenue_catalogue
                    or reservation["ownershipEpoch"] != draft.revenue_ownership_epoch
                    or reservation["messageId"] != str(latest_client(session, chat.id))):
                code = "revenue_reply_unavailable"
        if code:
            draft.state, draft.reason = "stale", code
            queue_card(session, chat, draft, now, kind="owner")
            log(session, now, code)
            return None
        if dispatch_rate_limited(session, store.settings.sends_per_minute, now):
            return None
        draft.state, draft.attempt_at = "sending", now
        if reservation is not None:
            # If the process loses the reply before it can record the outcome, recovery resolves to unknown.
            enqueue_revenue(session, chat, "settle_reply", now, state="awaiting_outcome",
                            reservationId=reservation["commandId"], outcome="unknown")
        log(session, now, "business_send_attempt")
        return Target(chat.telegram_id, draft.text, chat.connection)


def send_current(store, candidate, target, fresh, now):
    with store.transaction() as (session, state):
        draft = session.get(Draft, candidate)
        if not draft or draft.state != "sending" or draft.text != target.text:
            return False
        chat = session.get(Chat, draft.chat_id)
        return not send_block(store, session, state, draft, chat, fresh, now)


def apply_outcome(record, outcome, now):
    record.state = outcome.state
    record.reason = outcome.reason
    if outcome.state == "retry":
        if record.retries >= 2:
            record.state = "failed"
        else:
            record.retries += 1
            record.due = now + timedelta(seconds=max(1, outcome.retry_after or 1))
    elif outcome.state == "sent":
        record.provider_id = outcome.message_id


def finish_send(store, candidate, outcome, now, *, reservation=None, settle=False):
    with store.transaction() as (session, _):
        draft = session.get(Draft, candidate)
        if reservation is not None and draft:
            complete_reservation(session, draft, reservation, outcome, now, settle)
            if outcome.state == "retry":
                outcome = Outcome("failed", outcome.reason)
        if not draft or draft.state != "sending":
            return
        apply_outcome(draft, outcome, now)
        chat = session.get(Chat, draft.chat_id)
        if draft.state == "sent":
            chat.replied = True
        elif draft.state in ("failed", "unknown"):
            queue_card(session, chat, draft, now, kind="owner")
        log(session, now, outcome.reason)


def complete_reservation(session, draft, reservation, outcome, now, settle):
    record = next((item for item in session.scalars(select(RevenueCommand).where(
        RevenueCommand.chat_id == draft.chat_id, RevenueCommand.state == "awaiting_outcome",
    )) if item.payload["reservationId"] == reservation["commandId"]), None)
    if not record:
        return
    if not settle:
        record.state = "rejected"
        return
    provider_id = draft.provider_id if draft.state == "sent" else outcome.message_id if outcome.state == "sent" else None
    if type(provider_id) is int and provider_id > 0:
        record.payload = {**record.payload, "outcome": "sent", "providerMessageId": str(provider_id)}
    elif outcome.state not in {"unknown", "sent"}:
        record.payload = {**record.payload, "outcome": "not_sent"}
    record.state, record.due = "queued", now


def begin_notification(store, now):
    with store.transaction() as (session, state):
        if state.retired:
            return None
        if not store.notify_confirmed(state):
            session.execute(update(Part).where(Part.state.in_(("queued", "retry")), Part.reason.is_(None))
                            .values(reason="notify_destination_unverified"))
            return None
        if dispatch_rate_limited(session, store.settings.sends_per_minute, now, notification=True):
            return None
        remaining = select(Part.number).where(Part.card_id == Card.id, Part.state != "sent").correlate(Card)
        part = session.scalar(select(Part).join(Card).where(
            Part.state.in_(("queued", "retry")), Part.due <= now,
            Part.number == remaining.order_by(Part.number).limit(1).scalar_subquery(),
        ).order_by(Card.created, Part.card_id, Part.number).limit(1))
        if part:
            card = session.get(Card, part.card_id)
            if card.chat_id:
                chat = session.get(Chat, card.chat_id)
                if (not chat or chat.connection != state.connection or chat.telegram_id not in store.settings.allowed_chats):
                    part.state, part.reason = "stale", "notify_source_excluded"
                    return None
            part.state, part.attempted = "sending", now
            log(session, now, "notify_attempt")
            return (part.card_id, part.number), Target(state.notify_chat, part.text)
    return None


def finish_notification(store, key, outcome: Outcome, now):
    with store.transaction() as (session, state):
        part = session.get(Part, key)
        if part and part.state == "sending":
            apply_outcome(part, outcome, now)
            if outcome.state == "retry" and (state.retired or not store.notify_confirmed(state)):
                part.state, part.reason = "stale", "notify_destination_unverified"
            log(session, now, outcome.reason)


def begin_owner_proposal(store, now):
    with store.transaction() as (session, state):
        if not state.owner_chat or state.paused or state.retired or state.mode != "APPROVAL":
            return None
        draft = session.scalar(select(Draft).where(
            Draft.state == "proposed", Draft.revision == state.revision, Draft.expires > now,
            Draft.owner_delivery.in_(("queued", "retry")), Draft.owner_due <= now,
        ).order_by(Draft.owner_due, Draft.id).limit(1))
        if not draft:
            return None
        chat = session.get(Chat, draft.chat_id)
        if (chat.paused or chat.manual or chat.telegram_id not in store.settings.allowed_chats
                or not store.authorized(session, chat, now)):
            draft.owner_delivery = "stale"
            return None
        if dispatch_rate_limited(session, store.settings.sends_per_minute, now):
            return None
        draft.owner_delivery = "sending"
        log(session, now, "owner_proposal_attempt")
        actions = (("Подтвердить", f"/approve {draft.id}"), ("Отклонить", f"/reject {draft.id}"))
        return draft.id, Target(state.owner_chat, f"Черновик для /context {chat.id}\n\n{draft.text}", actions=actions)


def finish_owner_proposal(store, draft_id, outcome, now):
    with store.transaction() as (session, state):
        draft = session.get(Draft, draft_id)
        if draft and draft.owner_delivery == "sending":
            draft.owner_delivery = outcome.state
            if outcome.state == "retry":
                chat = session.get(Chat, draft.chat_id)
                if (state.retired or state.paused or draft.state != "proposed" or draft.expires <= now
                        or state.mode != "APPROVAL" or state.revision != draft.revision
                        or chat.version != draft.version or not store.authorized(session, chat, now)):
                    draft.owner_delivery = "stale"
                else:
                    draft.owner_retries += 1
                    draft.owner_delivery = "retry" if draft.owner_retries <= 2 else "failed"
                    draft.owner_due = now + timedelta(seconds=max(1, outcome.retry_after or 1))
            log(session, now, "owner_proposal_" + draft.owner_delivery)
