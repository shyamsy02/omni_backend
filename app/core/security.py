import datetime
import hashlib
import hmac
from typing import Any
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from app.core.config import settings

ph = PasswordHasher()

def hash_password(password: str) -> str:
    """Hashes password using Argon2id."""
    return ph.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies password using Argon2id."""
    try:
        return ph.verify(hashed_password, plain_password)
    except VerifyMismatchError:
        return False

def create_jwt_token(data: dict[str, Any], expires_delta: datetime.timedelta | None = None) -> str:
    """Creates a JWT access token with 15-minute default expiry."""
    to_encode = data.copy()
    now = datetime.datetime.now(datetime.timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + datetime.timedelta(minutes=15)
    to_encode.update({"exp": expire, "iat": now})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm="HS256")

def decode_jwt_token(token: str) -> dict[str, Any]:
    """Decodes and verifies a JWT token."""
    return jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])

def hash_api_key(key: str) -> str:
    """HMAC-SHA256 hash of an API key using the pepper."""
    return hmac.new(
        settings.API_KEY_PEPPER.encode("utf-8"),
        key.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

def hash_magic_token(token: str) -> str:
    """SHA-256 hash of a magic link or verification token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
