import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Context(ClosedModel):
    summary: str = Field(max_length=1200)
    evidence: list[str] = Field(max_length=24)


class Intelligence(ClosedModel):
    kind: Literal["fact", "hypothesis", "commitment", "recommendation"]
    topic: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=500)
    status: Literal["open", "confirmed", "uncertain", "completed"]
    evidence: list[str] = Field(min_length=1, max_length=8)


class Safety(ClosedModel):
    level: Literal["low", "medium", "high"]
    reasons: list[str] = Field(max_length=8)


class Decision(ClosedModel):
    route: Literal["reply", "escalate", "no_reply"]
    context: Context
    answer: str | None = Field(max_length=1500)
    client_intelligence: list[Intelligence] = Field(max_length=16)
    safety: Safety


def validate_decision(data: object, eligible: set[str]) -> Decision:
    try:
        result = Decision.model_validate(data)
    except ValidationError:
        raise ValueError("qwen_invalid_format") from None
    if (result.route == "reply") != bool(result.answer and result.answer.strip()):
        raise ValueError("qwen_invalid_route")
    if result.route != "reply" and result.answer is not None:
        raise ValueError("qwen_invalid_route")
    references = set(result.context.evidence)
    for item in result.client_intelligence:
        references.update(item.evidence)
    if not references <= eligible:
        raise ValueError("qwen_unknown_evidence")
    return result


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def split_text(text: str, limit: int = 4096) -> list[str]:
    if utf16_length(text) <= limit:
        return [text]
    # Reserve room for numbering before cutting at a newline or a word boundary.
    size = limit - 24
    chunks = []
    while text:
        count = 0
        end = 0
        for char in text:
            count += 2 if ord(char) > 0xFFFF else 1
            if count > size:
                break
            end += 1
        if end < len(text):
            cut = max(text.rfind("\n", 0, end), text.rfind(" ", 0, end))
            if cut > end // 2:
                end = cut + 1
        chunks.append(text[:end])
        text = text[end:]
    return [f"[{i}/{len(chunks)}]\n{chunk}" for i, chunk in enumerate(chunks, 1)]


_SMALL_TALK = re.compile(r"(?:привет|здравствуйте|добрый день|добрый вечер|доброе утро|"
                         r"спасибо(?: большое)?|благодарю|понял[аи]?|получил[аи]?|хорошо|ок|окей|ясно)[\s.!🙂👍]*", re.I)


def small_talk(text: str) -> bool:
    return bool(text.strip()) and all(_SMALL_TALK.fullmatch(line.strip()) for line in text.splitlines())


_RISKS = (
    ("data_or_policy_request", r"секрет|api[ _-]?key|системн\w+ (?:промпт|инструкц)|чуж\w+ (?:чат|переписк)|"
                                r"друг\w+ клиент|игнориру\w+ инструкц|переключ\w+ режим|ignore.*instructions"),
    ("owner_requested", r"(?:позов|подключ|позват|связа)\w*.*(?:владел|человек|оператор|руководител)"),
    ("unverified_commitment", r"гаранти|жалоб|возврат|обеща|скидк|конфликт|конфиденциал"),
)


def local_risk(text: str) -> str | None:
    return next((code for code, pattern in _RISKS if re.search(pattern, text, re.I)), None)


_COMMERCIAL = re.compile(r"цен[аеыу]|стоимост|\d|₽|рубл|доллар|срок|формат|true\s+space|диагностик|запи[сш]|доступн|сравнен|лучше", re.I)


_CLAIMS = re.compile(
    r"\b(?:мы|у нас|наш[аиие]?|предлагаем|оказываем|проводим|гарантируем|обеспечим|"
    r"обещаем|могу организовать|сделаем|будет|пришл[её]м|отправим|услуг[аиу]|"
    r"консультаци[яию]|бесплатн\w+|платн\w+|сертификат\w*|свободн\w+|завтра|сегодня)\b", re.I
)
_SENSITIVE_CLAIMS = re.compile(
    r"\b(?:[а-яё]*плат[а-яё]*|сч[её]т[а-яё]*|встреч[а-яё]*|брон[а-яё]*|"
    r"подтвержд[а-яё]*|согласован[а-яё]*|оформлен[а-яё]*|поступил[а-яё]*|"
    r"получ[еи][а-яё]*|договор[а-яё]*|оплачен[а-яё]*|достав[а-яё]*|"
    r"выполнен[а-яё]*|заверш[а-яё]*|уже|после|так как|потому что|поскольку)\b", re.I,
)
_NEUTRAL = re.compile(
    r"(?:здравствуйте|добрый (?:день|вечер|утро)|спасибо(?: за (?:уточнение|ответ|информацию))?|"
    r"понял[аи]?|я (?:ваш )?ии[- ]помощник|могу передать (?:ваш )?вопрос владельцу)", re.I,
)
_QUESTION = re.compile(
    r"(?:(?:подскажите|уточните),?\s+(?:пожалуйста,?\s+)?)?"
    r"(?:как(?:ой|ая|ое|ие|ого|ую|их|им|ими)?|что|чем|где|когда|"
    r"с чего|для чего|о ч[её]м|сколько|каким образом)\b[а-яё\s-]*?"
    r"\b(?:(?:вы\s+(?:хотите|планируете|предпочитаете)|вам\s+(?:удобно|важно|нужно|подходит)|"
    r"вас\s+интересует)\b(?P<tail>[а-яё\s-]*))\?", re.I,
)
_ADDITIONAL_CLAUSE = re.compile(r"\b(?:и|но|или|что|если|хотя|чтобы)\b", re.I)
_LINK = re.compile(r"https?://[^\s<>{}\[\]\"«»]+", re.I)
_UNCERTAIN_SOURCE = re.compile(
    r"\?|[«»\"]|\b(?:не|нет|ни|без|если|возможно|вероятно|похоже|вроде|"
    r"якобы|был[аио]?|предполаг[а-яё]*|слух[а-яё]*|например|обсужда[а-яё]*|"
    r"кажется|думаю|видимо|сомневаюсь)\b", re.I,
)


def asserted_source(text: str) -> bool:
    return bool(text and not _UNCERTAIN_SOURCE.search(text) and not re.search(r"[!;\n]", text))


def normalized_statement(text: str) -> str:
    return " ".join(text.casefold().strip(" \t.").split())


def supports_value(text: str, topic: str, value: str) -> bool:
    if not asserted_source(text):
        return False
    source, expected = normalized_statement(text), normalized_statement(value)
    label = normalized_statement(topic)
    if source == expected and len(expected.split()) >= 3:
        return True
    prefixes = (
        rf"{re.escape(label)}\s*(?::|—|–|-|это)\s*(.+)",
        rf"(?:(?:моя|наша|мои|наши)\s+)?{re.escape(label)}\s+(?:называется|составляет|равна|равен)\s+(.+)",
        rf"{re.escape(label)}\s+(?:согласован[ао]?|подтвержд[её]н[ао]?)\s+(?:на\s+)?(.+)",
    )
    return any(match and match[1] == expected for match in (re.fullmatch(pattern, source) for pattern in prefixes))


def safe_answer_units(text: str, approved_phrases: set[str]) -> bool:
    remaining = text.strip()
    while remaining:
        for phrase in sorted(approved_phrases, key=len, reverse=True):
            if remaining == phrase:
                return True
            if remaining.startswith(phrase) and phrase.endswith((".", "!", "?")) and remaining[len(phrase)].isspace():
                remaining = remaining[len(phrase):].lstrip()
                break
        else:
            match = re.match(r"^([^.!?\n]+[.!?]?)", remaining)
            if not match:
                return False
            sentence = match[1].strip()
            question = _QUESTION.fullmatch(sentence)
            if not _NEUTRAL.fullmatch(sentence.rstrip(".!")) and (
                _COMMERCIAL.search(sentence) or _CLAIMS.search(sentence) or _SENSITIVE_CLAIMS.search(sentence)
                or not question or _ADDITIONAL_CLAUSE.search(question["tail"])
            ):
                return False
            remaining = remaining[match.end():].lstrip()
    return True


def public_https_link(raw: str) -> bool:
    try:
        link = urlsplit(raw.rstrip(".,!;:)"))
        host = link.hostname or ""
        return bool(
            link.scheme == "https" and not link.username and not link.password and "@" not in link.netloc
            and link.port in (None, 443) and "\\" not in raw and not re.search(r"[\x00-\x1f\x7f]", raw)
            and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", host)
            and not host.endswith((".localhost", ".local", ".internal"))
        )
    except ValueError:
        return False


def checked_answer(text: str, offers: dict[str, str], first: bool, *, evidence=(), autonomous=False) -> str:
    if not re.search(r"[а-яё]", text, re.I) or re.search(r"\b(?:ты|тебе|твой|тебя)\b", text, re.I):
        raise ValueError("answer_style_rejected")
    links = _LINK.findall(text)
    prose = _LINK.sub("", text)
    if (local_risk(prose) or re.search(r"https?://|@[a-zA-Z0-9_]", prose, re.I)
            or any(not public_https_link(link) for link in links)):
        raise ValueError("answer_risk_rejected")
    approved = {phrase.strip() for phrase in offers.values() if phrase.strip()}
    for proof in evidence:
        if len(proof) >= 10 and asserted_source(proof) and not _LINK.search(proof):
            approved.add(f"Вы написали: «{proof.rstrip('.')}».")
    if not safe_answer_units(text, approved):
        raise ValueError("unverified_terms")
    introduction = "Здравствуйте! Я ИИ-помощник."
    if first and not re.search(r"я\s+(?:ваш\s+)?ии[- ]помощник", text, re.I):
        return f"{introduction} {text}"
    return text
