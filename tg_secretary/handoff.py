from hashlib import sha256
import hmac
import re
from urllib.parse import urlsplit

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from .admin import lead_values
from .cards import enqueue, render_card
from .schema import Lead, Receipt
from .store import log, new_id
from .telegram import CODE_PATTERN, utc_now


PATH = "/v1/handoffs/threads"
_IDENTIFIER = re.compile(r"[A-Za-z0-9._-]{1,100}")
_HEADER_SIGNATURE = re.compile(r"[0-9a-f]{64}")


class Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    external_source_id: str = Field(min_length=1, max_length=100)
    threads_username: str | None = Field(default=None, max_length=100)
    source_thread_url: str | None = Field(default=None, max_length=500)
    original_request: str | None = Field(default=None, max_length=2000)
    source_conversation: list[str] = Field(default_factory=list, max_length=30)
    conversation_summary: str | None = Field(default=None, max_length=5000)
    offer: str | None = Field(default=None, max_length=2500)
    replies: list[str] = Field(default_factory=list, max_length=30)
    commitments: list[str] = Field(default_factory=list, max_length=30)
    status: str | None = Field(default=None, max_length=200)
    next_action: str | None = Field(default=None, max_length=1000)


def signature(key, key_id, timestamp, request_id, body):
    canonical = "\n".join(("POST", PATH, key_id, timestamp, request_id, sha256(body).hexdigest()))
    return hmac.new(key.encode(), canonical.encode(), sha256).hexdigest()


def verified(settings, headers, body, now):
    key = settings.threads_key.get_secret_value()
    key_id = headers.get("X-Key-Id", "")
    timestamp = headers.get("X-Timestamp", "")
    request_id = headers.get("Idempotency-Key", "")
    supplied = headers.get("X-Signature", "")
    if (len(key) < 32 or key_id != settings.threads_key_id or not _IDENTIFIER.fullmatch(request_id)
            or not re.fullmatch(r"[0-9]{1,12}", timestamp) or not _HEADER_SIGNATURE.fullmatch(supplied)
            or abs(int(now.timestamp()) - int(timestamp)) > settings.threads_clock_seconds):
        return False
    return hmac.compare_digest(supplied, signature(key, key_id, timestamp, request_id, body))


def payload_for(body):
    data = Handoff.model_validate_json(body).model_dump()
    if not _IDENTIFIER.fullmatch(data["external_source_id"]):
        raise ValueError("external_source_id")
    url = data.get("source_thread_url")
    if url:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc not in {"threads.net", "www.threads.net", "threads.com", "www.threads.com"}:
            raise ValueError("thread_url")
    for key, value in data.items():
        if isinstance(value, list):
            if any(len(item) > 3000 for item in value):
                raise ValueError("item_length")
            data[key] = [CODE_PATTERN.sub("[код скрыт]", item) for item in value]
        elif isinstance(value, str):
            data[key] = CODE_PATTERN.sub("[код скрыт]", value)
    if not _IDENTIFIER.fullmatch(data["external_source_id"]):
        raise ValueError("external_source_id")
    return data


def accept(store, headers, body, now):
    if len(body) > store.settings.threads_body_bytes:
        return 413, {"error": "body_too_large"}
    if not verified(store.settings, headers, body, now):
        return 401, {"error": "signature_rejected"}
    try:
        payload = payload_for(body)
    except (ValidationError, ValueError):
        return 422, {"error": "invalid_handoff"}
    request_id = f"{headers['X-Key-Id']}:{headers['Idempotency-Key']}"
    body_hash = sha256(body).hexdigest()
    with store.transaction() as (session, state):
        if state.retired or (store.removals and store.removals.lead_blocked(payload["external_source_id"])):
            return 410, {"error": "inactive_handoff"}
        receipt = session.get(Receipt, request_id)
        if receipt:
            if receipt.body_hash != body_hash:
                return 409, {"error": "handoff_conflict"}
            return 200, {"lead_id": receipt.lead_id}
        existing = session.scalar(select(Lead).where(Lead.external_source_id == payload["external_source_id"]))
        if existing:
            if existing.body_hash != body_hash:
                return 409, {"error": "handoff_conflict"}
            session.add(Receipt(key=request_id, body_hash=body_hash, lead_id=existing.id))
            return 200, {"lead_id": existing.id}
        lead = Lead(id=new_id(), external_source_id=payload["external_source_id"], payload=payload,
                    body_hash=body_hash, created=now)
        session.add(lead)
        session.flush()
        session.add(Receipt(key=request_id, body_hash=body_hash, lead_id=lead.id))
        enqueue(session, f"threads:{lead.id}", "new", render_card("new", lead.id, lead_values(lead)), now,
                lead_id=lead.id)
        log(session, now, "threads_handoff_accepted")
        return 201, {"lead_id": lead.id}


def threads_handler(store, gate, storage_ready):
    window = None
    count = 0

    async def handler(request):
        nonlocal count, window
        now = utc_now()
        bucket = int(now.timestamp()) // 60
        if window != bucket:
            window, count = bucket, 0
        count += 1
        if count > store.settings.threads_requests_per_minute:
            return web.json_response({"error": "rate_limit"}, status=429)
        if request.content_type != "application/json":
            return web.json_response({"error": "json_required"}, status=415)
        body = await request.read()
        async with gate:
            if not store.settings.enable_network or not storage_ready():
                return web.json_response({"error": "storage_unavailable"}, status=503)
            status, result = accept(store, request.headers, body, now)
        return web.json_response(result, status=status)

    return handler
