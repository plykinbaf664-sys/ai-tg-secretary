from datetime import timedelta
import json

from aiogram.types import Update
import httpx
import pytest

from tg_secretary.config import Settings
from tg_secretary.qwen import Qwen
from tg_secretary.telegram import Business, Connection, Deletion, Envelope, OwnerCommand, normalize

from conftest import NOW


def fixture_settings():
    return Settings(
        database_url="postgresql+psycopg://synthetic:synthetic@127.0.0.1/unused", telegram_owner_id=71,
        qwen_base_url="https://synthetic.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
        qwen_api_key="synthetic-test-key",
    )


async def test_v15_v18_v28_qwen_synthetic_preflight_exact_transport_and_usage():
    requests = []

    async def handle(request):
        data = json.loads(request.content)
        requests.append(data)
        assert request.url.path == "/compatible-mode/v1/chat/completions"
        assert request.url.host == "synthetic.ap-southeast-1.maas.aliyuncs.com"
        assert request.headers["Authorization"] == "Bearer synthetic-test-key"
        assert data["model"] == "qwen3.8-flash"
        assert data["max_tokens"] == 1000
        assert data["response_format"] == {"type": "json_object"}
        assert "tools" not in data and data["enable_thinking"] is False
        assert "synthetic:1" in data["messages"][1]["content"]
        return httpx.Response(200, json={
            "model": "qwen3.8-flash", "usage": {"total_tokens": 300, "prompt_tokens": 210, "completion_tokens": 90},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "route": "no_reply", "answer": None, "context": {"summary": "", "evidence": ["synthetic:1"]},
                "safety": {"level": "low", "reasons": []}, "client_intelligence": [],
            })}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        model = Qwen(fixture_settings(), client)
        assert await model.preflight()
    assert len(requests) == 1


@pytest.mark.parametrize("response", [httpx.Response(401), httpx.Response(200, json={"model": "other"})])
async def test_v15_rejected_qwen_transport(response):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: response)) as client:
        assert not await Qwen(fixture_settings(), client).preflight()


def normal(update):
    return normalize(Update.model_validate({"update_id": 42, **update}), 71, 700).event


def test_normalizes_four_business_types_and_owner_commands():
    owner = {"id": 71, "is_bot": False, "first_name": "Owner"}
    client = {"id": 101, "is_bot": False, "first_name": "Client"}
    bot = {"id": 700, "is_bot": True, "first_name": "Synthetic"}
    private = {"id": 101, "type": "private"}
    date = int(NOW.timestamp())
    message = {"message_id": 1, "date": date, "business_connection_id": "fixture",
               "chat": private, "from": client, "caption": "Подпись"}
    connection = {"id": "fixture", "user": owner, "user_chat_id": 71, "date": date,
                  "is_enabled": True, "rights": {"can_reply": True}}
    assert normal({"business_connection": connection}) == Connection("fixture", 71, True, True)
    assert normal({"business_connection": {**connection, "user": client}}) is None
    initial = normal({"business_message": message})
    assert isinstance(initial, Business) and initial.text == "Подпись" and initial.author == "client"
    editing = normal({"edited_business_message": {**message, "edit_date": date + 3}})
    assert editing.changed == NOW + timedelta(seconds=3)
    reflected = normal({"business_message": {**message, "from": owner, "sender_business_bot": bot}})
    assert reflected.author == "secretary"
    assert normal({"deleted_business_messages": {"business_connection_id": "fixture",
                                                 "chat": private, "message_ids": [1, 2]}}) == Deletion("fixture", 101, (1, 2))
    personal = {"message_id": 2, "date": date, "chat": {"id": 71, "type": "private"},
                "from": owner, "text": "/start"}
    assert normal({"message": personal}) == OwnerCommand(71, 71, "/start")
    assert normal({"message": {**personal, "chat": {"id": -100, "type": "group"}}}) is None
    callback = {"id": "callback", "from": owner, "chat_instance": "chat", "data": "/approve synthetic",
                "message": {**personal, "from": bot}}
    assert normal({"callback_query": callback}).callback == "callback"
    assert normal({"callback_query": {**callback, "message": personal}}) is None
