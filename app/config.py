"""配置只从环境变量读取，代码里不写任何密钥。变量说明见 .env.example。"""
from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"缺少环境变量 {name}（见 .env.example）")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    mobile_enc_key: str
    mobile_hash_key: str
    lead_holding_limit_default: int


def get_settings() -> Settings:
    limit = int(os.environ.get("LEAD_HOLDING_LIMIT_DEFAULT", "150"))
    if limit <= 0:
        raise ConfigError("LEAD_HOLDING_LIMIT_DEFAULT 必须是正整数")
    return Settings(
        database_url=_required("DATABASE_URL"),
        mobile_enc_key=_required("LEAD_MOBILE_ENC_KEY"),
        mobile_hash_key=_required("LEAD_MOBILE_HASH_KEY"),
        lead_holding_limit_default=limit,
    )
