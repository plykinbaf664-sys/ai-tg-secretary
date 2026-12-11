from collections import defaultdict
import re

from sqlalchemy import select

from .schema import Fact, Lead, Message


def history(session, chat_id, page=1, size=20):
    return session.scalars(
        select(Message).where(Message.chat_id == chat_id).order_by(Message.sent.desc(), Message.id.desc())
        .limit(size).offset((page - 1) * size)
    ).all()


def message_data(message, limit=None):
    return {"id": f"m:{message.id}:{message.version}", "date": message.sent.isoformat(),
            "author": message.author, "text": message.text[:limit] if message.text else "",
            "attachment": message.attachment, "deleted": message.deleted,
            "truncated": bool(limit is not None and message.text and len(message.text) > limit)}


def terms(text):
    return {word[:6] for word in re.findall(r"[^\W_]{4,}", text.casefold())
            if word not in {"подскажите", "можете", "пожалуйста", "сейчас", "который"}}


def context_for(session, chat, *, include_owner=False, char_budget=6500):
    query = select(Message).where(Message.chat_id == chat.id, ~Message.deleted)
    if not include_owner:
        query = query.where(Message.author.in_(("client", "secretary")))
    else:
        query = query.where(Message.author.in_(("client", "secretary", "owner")))
    series = session.scalars(query.where(Message.id.in_(chat.batch_ids)).order_by(Message.sent, Message.id)).all()
    recent = session.scalars(query.order_by(Message.sent.desc(), Message.id.desc()).limit(8)).all()
    words = terms(" ".join(message.text or "" for message in series))
    older = []
    if words:
        candidates = session.scalars(query.where(Message.text.is_not(None)).order_by(Message.sent, Message.id))
        ranked = []
        for item in candidates:
            overlap = len(words & terms(item.text))
            if overlap:
                commitment = bool(re.search(r"договор|подтверж|согласова|обязу", item.text, re.I))
                ranked.append((overlap + int(commitment) * 2, item.sent, item.id, item))
        older = [item[3] for item in sorted(ranked, reverse=True)[:6]]
    seen = set()
    selected = []
    for message in [*series, *older, *recent]:
        if message.id in seen or char_budget < 100 or len(selected) >= 24:
            continue
        data = message_data(message, limit=min(char_budget - 100, 1000))
        selected.append(data)
        seen.add(message.id)
        char_budget -= len(data["text"]) + 100
    return selected


def facts_for(session, chat_id):
    data = defaultdict(list)
    for record in session.scalars(select(Fact).where(Fact.chat_id == chat_id, ~Fact.invalid).order_by(Fact.id.desc())):
        category = {"fact": "facts", "commitment": "commitments", "hypothesis": "hypotheses",
                    "recommendation": "recommendations"}[record.kind]
        if record.status == "uncertain" and record.kind != "recommendation":
            category = "hypotheses"
        if len(data[category]) < 8:
            data[category].append(f"{record.topic} — {record.value} ({record.status}; {', '.join(record.evidence)})")
    return data


def lead_for(session, chat_id):
    return session.scalar(select(Lead).where(Lead.chat_id == chat_id))
