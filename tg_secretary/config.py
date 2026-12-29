import re
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


QWEN_MODEL = "qwen3.8-flash"
QWEN_ENDPOINT = re.compile(
    r"https://[a-z0-9][a-z0-9-]*\.ap-southeast-1\.maas\.aliyuncs\.com/compatible-mode/v1"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: SecretStr
    business_bot_token: SecretStr = SecretStr("")
    telegram_owner_id: int = Field(gt=0)
    notify_bot_token: SecretStr = SecretStr("")
    notify_chat_id: int | None = None
    qwen_api_key: SecretStr = SecretStr("")
    qwen_model: Literal["qwen3.8-flash"] = QWEN_MODEL
    qwen_base_url: str = ""
    agent_mode: Literal["OBSERVE"] = "OBSERVE"
    auto_reply_enabled: bool = False
    live_autonomous_approved: bool = False
    enable_network: bool = False
    revenue_enabled: bool = False
    revenue_origin: str = ""
    revenue_token: SecretStr = SecretStr("")
    revenue_timeout_seconds: int = Field(default=5, ge=1, le=30)
    test_chat_ids: str = ""
    business_chat_ids: str = ""
    business_connection_id: str = ""
    threads_key_id: str = "v1"
    threads_key: SecretStr = SecretStr("")
    threads_requests_per_minute: int = Field(default=30, gt=0)
    threads_clock_seconds: int = Field(default=300, ge=10, le=600)
    threads_body_bytes: int = Field(default=32768, ge=1024, le=131072)
    silence_seconds: int = Field(default=5, ge=1)
    series_seconds: int = Field(default=25, ge=1)
    draft_seconds: int = Field(default=900, ge=30)
    code_seconds: int = Field(default=900, ge=30)
    qwen_timeout_seconds: int = Field(default=20, ge=1, le=120)
    qwen_input_tokens: int = Field(default=12000, ge=3000, le=100000)
    qwen_output_tokens: int = Field(default=1000, ge=150, le=4000)
    qwen_daily_tokens: int = Field(default=60000, ge=0)
    qwen_daily_calls: int = Field(default=100, ge=0)
    qwen_chat_daily_calls: int = Field(default=15, ge=0)
    qwen_calls_per_minute: int = Field(default=10, ge=1)
    sends_per_minute: int = Field(default=25, ge=1)
    listen_host: str = "127.0.0.1"
    listen_port: int = Field(default=8080, ge=1, le=65535)
    erasure_register: Path | None = None
    erasure_key: SecretStr = SecretStr("")
    retention_days: int = Field(default=30, ge=1)
    audit_retention_days: int = Field(default=30, ge=1)
    storage_proof_file: Path | None = None
    storage_public_key: str = ""
    storage_marker: Path | None = None
    storage_data_directory: str = ""

    @model_validator(mode="after")
    def validate_settings(self):
        if self.series_seconds < self.silence_seconds:
            raise ValueError("series_seconds must cover silence_seconds")
        if self.qwen_base_url and not QWEN_ENDPOINT.fullmatch(self.qwen_base_url):
            raise ValueError("Qwen endpoint must be the approved Singapore workspace")
        if self.enable_network and (
            not self.business_bot_token.get_secret_value()
            or self.erasure_register is None
            or len(self.erasure_key.get_secret_value()) < 32
        ):
            raise ValueError("Network requires bot token and independent erasure register")
        if min(self.allowed_chats, default=1) <= 0:
            raise ValueError("Only positive private chat IDs are allowed")
        if self.revenue_enabled and (
            not valid_revenue_origin(self.revenue_origin)
            or not re.fullmatch(r"th1_[A-Za-z0-9_-]+", self.revenue_token.get_secret_value())
        ):
            raise ValueError("Revenue integration requires an approved origin and bearer credential")
        return self

    @property
    def allowed_chats(self) -> set[int]:
        return {
            int(value.strip()) for ids in (self.test_chat_ids, self.business_chat_ids)
            for value in ids.split(",") if value.strip()
        }


def valid_revenue_origin(value):
    if not value or re.search(r"[\\\s\x00-\x1f\x7f]", value):
        return False
    try:
        url = urlsplit(value)
        port = url.port
        if (not url.hostname or url.username is not None or url.password is not None
                or url.path not in ("", "/") or "?" in value or "#" in value):
            return False
        if url.scheme == "https":
            return port != 0
        return url.scheme == "http" and port != 0 and ip_address(url.hostname).is_loopback
    except ValueError:
        return False
