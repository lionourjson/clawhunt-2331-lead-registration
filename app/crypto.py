"""手机号入库加密（Fernet / AES-128-CBC + HMAC）与查重哈希（HMAC-SHA256）。密钥只从环境变量读。"""
from __future__ import annotations

import hashlib
import hmac

from cryptography.fernet import Fernet

from app.config import get_settings


def encrypt_mobile(mobile: str) -> str:
    return Fernet(get_settings().mobile_enc_key.encode()).encrypt(mobile.encode()).decode()


def decrypt_mobile(token: str) -> str:
    return Fernet(get_settings().mobile_enc_key.encode()).decrypt(token.encode()).decode()


def hash_mobile(mobile: str) -> str:
    key = get_settings().mobile_hash_key.encode()
    return hmac.new(key, mobile.encode(), hashlib.sha256).hexdigest()
