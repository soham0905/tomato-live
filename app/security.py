"""Small, dependency-free password and token helpers."""

import base64
import hashlib
import hmac
import os
from datetime import UTC, datetime, timedelta

import jwt

from app.config import settings


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt_b64, digest_b64 = stored.split("$", 2)
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt_b64), 310_000
        )
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))
    except (ValueError, TypeError):
        return False


def issue_token(actor_id: str, role: str) -> str:
    now = datetime.now(UTC)
    payload = {"sub": actor_id, "role": role, "iat": now, "exp": now + timedelta(hours=2)}
    return jwt.encode(payload, settings().jwt_secret, algorithm="HS256")


def decode_token(token: str) -> dict[str, str]:
    return jwt.decode(token, settings().jwt_secret, algorithms=["HS256"])

