from .policy import split_text
from .schema import Card, Part


UNKNOWN = "Неизвестно"
REASONS = {
    "consent_missing": "Нет действующего разрешения клиента на обработку в Qwen.",
    "qwen_unavailable": "Поставщик модели недоступен.",
    "qwen_invalid_format": "Модель вернула некорректные данные.",
    "qwen_result_expired": "Результат модели поступил после истечения срока черновика.",
    "qwen_budget": "Достигнут лимит обращений к модели.",
    "owner_requested": "Клиент просит участия владельца.",
    "data_or_policy_request": "Запрошены закрытые данные или изменение правил.",
    "unverified_commitment": "Нужно проверить условия или спорное обещание.",
    "unverified_terms": "Условия ответа отсутствуют в подтверждённом профиле.",
    "model_risk": "Модель предложила передать диалог владельцу.",
    "missing_context": "Для ответа недостаточно проверяемых сведений.",
    "connection_unverified": "Не подтверждены подключение или права Business.",
    "generation_interrupted": "Обработка прервана. Ответьте клиенту вручную.",
    "answer_style_rejected": "Черновик не соответствует стилю.",
    "answer_risk_rejected": "Черновик не прошёл проверку безопасности.",
    "telegram_delivery_unknown": "Отправка могла состояться. Проверьте чат перед повторным ответом.",
    "telegram_send_rejected": "Telegram отклонил отправку.",
    "outside_reply_window": "Окно ответа в Telegram истекло.",
}


def reason_text(code: str) -> str:
    return REASONS.get(code, code)


def render_card(kind: str, context_id: str, values: dict, *, first: bool = False) -> str:
    titles = {"new": "Новый клиент", "change": "Значимое изменение", "owner": "Требуется владелец"}
    order = [
        ("intent", "Намерение"), ("reason", "Причина участия владельца / риск"),
        ("next_action", "Следующий шаг"), ("name", "Имя"), ("username", "Username"),
        ("contact", "Способ связи"), ("source", "Источник"), ("confidence", "Уверенность"),
        ("channel", "Текущий канал"), ("company", "Подтверждённая компания"),
        ("original_request", "Первоначальный запрос"), ("context", "Существенный контекст"),
        ("needs", "Потребности"), ("offer", "Предложения агента"), ("replies", "Ответы клиента"),
        ("commitments", "Договорённости и обещания сторон"), ("objections", "Возражения"),
        ("status", "Статус"), ("url", "Исходная ссылка Threads"),
        ("answer", "Черновик или причина отсутствия"), ("facts", "Подтверждённые факты"),
        ("hypotheses", "Гипотезы"), ("recommendations", "Рекомендации"), ("evidence", "Доказательства"),
    ]
    lines = [titles[kind] + (" • первое обращение" if first and kind != "new" else ""),
             f"/context {context_id}"]
    for key, label in order:
        value = values.get(key)
        if isinstance(value, list):
            value = "\n".join(str(item) for item in value)
        lines.append(f"{label} — {value or UNKNOWN}")
    return "\n".join(lines)


def enqueue(session, card_id, kind, text, now, *, chat_id=None, lead_id=None):
    if session.get(Card, card_id) is not None:
        return
    session.add(Card(id=card_id, kind=kind, created=now, chat_id=chat_id, lead_id=lead_id))
    session.flush()
    session.add_all(
        Part(card_id=card_id, number=number, text=part, state="queued", due=now)
        for number, part in enumerate(split_text(text), 1)
    )
