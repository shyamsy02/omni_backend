"""FastAPI routes for Dedicated Bot Configurator (/api/v1/bots)."""
import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import time
from collections import defaultdict
from typing import Literal

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_member, get_db
from app.core.config import settings
from app.models.database.bots import Bot
from app.models.database.foundation import Member

router = APIRouter(prefix="/bots", tags=["Bots"])

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
KEY_PREFIX = "tbk_"
KEY_RANDOM_LEN = 32
REJECTION_LIMIT = 248  # 62 * 4 = 248; discard bytes >= 248 for zero modulo bias

# Simple sliding-window rate limits for /test (20/min per user, 100/day per org)
_USER_TEST_HITS: dict[int, list[float]] = defaultdict(list)
_ORG_TEST_HITS: dict[int, list[float]] = defaultdict(list)


def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt_key(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    return _fernet().encrypt(raw.strip().encode("utf-8")).decode("utf-8")


def _decrypt_key(enc: str | None) -> str | None:
    if not enc:
        return None
    try:
        return _fernet().decrypt(enc.encode("utf-8")).decode("utf-8")
    except Exception:
        return None


def generate_bot_secret_key() -> tuple[str, str, str]:
    """Generates `tbk_<32 alphanumeric chars>` using rejection sampling (bytes < 248).

    Returns (plaintext_key, prefix, sha256_hex).
    """
    chars: list[str] = []
    while len(chars) < KEY_RANDOM_LEN:
        for b in secrets.token_bytes(64):
            if b < REJECTION_LIMIT:
                chars.append(ALPHABET[b % 62])
                if len(chars) == KEY_RANDOM_LEN:
                    break
    raw = f"{KEY_PREFIX}{''.join(chars)}"
    return raw, raw[:12], hash_bot_key(raw)


def hash_bot_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


async def resolve_bot_by_key(raw_key: str, db: AsyncSession) -> Bot | None:
    """Derives org_id and bot_id strictly from X-Bot-Key SHA-256 lookup."""
    if not raw_key.startswith(KEY_PREFIX):
        return None
    h = hash_bot_key(raw_key)
    now = datetime.datetime.now(datetime.timezone.utc)
    res = await db.execute(
        select(Bot).where(
            or_(
                Bot.secret_hash == h,
                (Bot.prev_secret_hash == h) & (Bot.prev_expires_at > now),
            )
        )
    )
    return res.scalar_one_or_none()


def _require_bot_manager(member: Member) -> None:
    if member.role not in ("owner", "admin", "supervisor"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bot manager role required")


def _bot_view(bot: Bot) -> dict:
    return {
        "id": bot.id,
        "name": bot.name,
        "kind": bot.kind,
        "domain": bot.domain,
        "teamId": bot.team_id,
        "greeting": bot.greeting,
        "instructions": bot.instructions,
        "handoffKeywords": bot.handoff_keywords,
        "active": bot.is_active,
        "llmProvider": bot.llm_provider,
        "llmModel": bot.llm_model,
        "temperature": bot.temperature,
        "hasLlmKey": bool(bot.llm_credentials_enc),
        "dailyTokenLimit": bot.daily_token_limit,
        "secretPrefix": bot.secret_prefix,
        "prevExpiresAt": bot.prev_expires_at.isoformat() if bot.prev_expires_at else None,
        "memoryEnabled": bot.memory_enabled,
        "resumeWindowDays": bot.resume_window_days,
        "requireOtpForLinking": bot.require_otp_for_linking,
        "toolIds": bot.tool_ids or [],
        "createdAt": bot.created_at.isoformat() if bot.created_at else None,
    }


# --- Schemas ---

LLMProvider = Literal["deepseek", "openai", "anthropic", "gemini"]


class CreateBotRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["native", "botonic"] = "native"
    domain: str = Field(default="general", max_length=64)
    teamId: int | None = None
    greeting: str | None = None
    instructions: str | None = None
    handoffKeywords: str | None = None
    active: bool = True
    llmProvider: LLMProvider = "deepseek"
    llmModel: str = Field(default="deepseek-chat", max_length=80)
    temperature: float = Field(default=0.3, ge=0.0, le=1.0)
    llmApiKey: str | None = None
    secretKey: str | None = None
    memoryEnabled: bool = True
    resumeWindowDays: int = Field(default=7, ge=1, le=365)
    requireOtpForLinking: bool = False
    toolIds: list[int] = Field(default_factory=list)


class UpdateBotRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    kind: Literal["native", "botonic"] | None = None
    domain: str | None = Field(default=None, max_length=64)
    teamId: int | None = None
    greeting: str | None = None
    instructions: str | None = None
    handoffKeywords: str | None = None
    active: bool | None = None
    llmProvider: LLMProvider | None = None
    llmModel: str | None = Field(default=None, max_length=80)
    temperature: float | None = Field(default=None, ge=0.0, le=1.0)
    llmApiKey: str | None = None
    memoryEnabled: bool | None = None
    resumeWindowDays: int | None = Field(default=None, ge=1, le=365)
    requireOtpForLinking: bool | None = None
    toolIds: list[int] | None = None


class RotateKeyRequest(BaseModel):
    graceMinutes: Literal[0, 15, 60] = 15


class TestBotRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict[str, str]] = Field(default_factory=list)
    simulateReturningUser: bool = False


# --- Routes ---

@router.get("")
async def list_bots(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(Bot).where(Bot.org_id == current_member.org_id).order_by(Bot.id.desc())
    )
    return {"bots": [_bot_view(b) for b in res.scalars().all()]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_bot(
    req: CreateBotRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_bot_manager(current_member)
    custom = (req.secretKey or "").strip()
    if custom:
        if not re.fullmatch(r"[A-Za-z0-9]{12,64}", custom):
            raise HTTPException(
                status_code=400,
                detail="Bot secret key must be 12-64 alphanumeric characters (letters and numbers only)",
            )
        raw_key = custom
        prefix = custom[:12]
        secret_hash = hash_bot_key(custom)
    else:
        raw_key, prefix, secret_hash = generate_bot_secret_key()

    bot = Bot(
        org_id=current_member.org_id,
        name=req.name.strip(),
        kind=req.kind,
        domain=req.domain,
        team_id=req.teamId,
        greeting=req.greeting,
        instructions=req.instructions,
        handoff_keywords=req.handoffKeywords,
        is_active=req.active,
        llm_provider=req.llmProvider,
        llm_model=req.llmModel,
        temperature=req.temperature,
        llm_credentials_enc=_encrypt_key(req.llmApiKey),
        secret_prefix=prefix,
        secret_hash=secret_hash,
        memory_enabled=req.memoryEnabled,
        resume_window_days=req.resumeWindowDays,
        require_otp_for_linking=req.requireOtpForLinking,
        tool_ids=req.toolIds,
        created_by=current_member.id,
    )
    db.add(bot)
    await db.flush()
    return {"bot": _bot_view(bot), "secretKey": raw_key}


@router.patch("/{bot_id}")
async def update_bot(
    bot_id: int,
    req: UpdateBotRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_bot_manager(current_member)
    res = await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == current_member.org_id))
    bot = res.scalar_one_or_none()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    if req.name is not None:
        bot.name = req.name.strip()
    if req.kind is not None:
        bot.kind = req.kind
    if req.domain is not None:
        bot.domain = req.domain
    if req.teamId is not None:
        bot.team_id = req.teamId
    if req.greeting is not None:
        bot.greeting = req.greeting
    if req.instructions is not None:
        bot.instructions = req.instructions
    if req.handoffKeywords is not None:
        bot.handoff_keywords = req.handoffKeywords
    if req.active is not None:
        bot.is_active = req.active
    if req.llmProvider is not None:
        bot.llm_provider = req.llmProvider
    if req.llmModel is not None:
        bot.llm_model = req.llmModel
    if req.temperature is not None:
        bot.temperature = req.temperature
    if req.llmApiKey is not None and req.llmApiKey.strip():
        bot.llm_credentials_enc = _encrypt_key(req.llmApiKey)
    if req.memoryEnabled is not None:
        bot.memory_enabled = req.memoryEnabled
    if req.resumeWindowDays is not None:
        bot.resume_window_days = req.resumeWindowDays
    if req.requireOtpForLinking is not None:
        bot.require_otp_for_linking = req.requireOtpForLinking
    if req.toolIds is not None:
        bot.tool_ids = req.toolIds

    await db.flush()
    return {"bot": _bot_view(bot)}


@router.delete("/{bot_id}")
async def delete_bot(
    bot_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_bot_manager(current_member)
    res = await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == current_member.org_id))
    bot = res.scalar_one_or_none()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")
    await db.delete(bot)
    await db.flush()
    return {"ok": True}


@router.post("/{bot_id}/rotate-key")
async def rotate_bot_key(
    bot_id: int,
    req: RotateKeyRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_bot_manager(current_member)
    res = await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == current_member.org_id))
    bot = res.scalar_one_or_none()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    raw_key, prefix, new_hash = generate_bot_secret_key()
    now = datetime.datetime.now(datetime.timezone.utc)

    if req.graceMinutes > 0 and bot.secret_hash:
        bot.prev_secret_hash = bot.secret_hash
        bot.prev_expires_at = now + datetime.timedelta(minutes=req.graceMinutes)
    else:
        bot.prev_secret_hash = None
        bot.prev_expires_at = None

    bot.secret_prefix = prefix
    bot.secret_hash = new_hash
    await db.flush()
    return {"bot": _bot_view(bot), "secretKey": raw_key}


def _check_test_rate_limit(member_id: int, org_id: int) -> None:
    now = time.time()
    user_hits = [t for t in _USER_TEST_HITS[member_id] if now - t < 60]
    if len(user_hits) >= 20:
        raise HTTPException(status_code=429, detail="Test rate limit (20/min per user) exceeded")
    user_hits.append(now)
    _USER_TEST_HITS[member_id] = user_hits

    org_hits = [t for t in _ORG_TEST_HITS[org_id] if now - t < 86400]
    if len(org_hits) >= 100:
        raise HTTPException(status_code=429, detail="Daily org test limit (100/day) exceeded")
    org_hits.append(now)
    _ORG_TEST_HITS[org_id] = org_hits


async def _call_llm(
    provider: str,
    model: str,
    temperature: float,
    api_key: str | None,
    system_prompt: str,
    history: list[dict[str, str]],
    user_msg: str,
) -> tuple[str, int]:
    """Calls the configured LLM provider with max_tokens=512. Returns (reply, total_tokens)."""
    messages = [{"role": "system", "content": system_prompt}]
    for h in history[-8:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])[:1000]})
    messages.append({"role": "user", "content": user_msg})

    if provider == "deepseek":
        key = api_key or settings.DEEPSEEK_API_KEY_1 or os.getenv("DEEPSEEK_API_KEY_1") or os.getenv("DEEPSEEK_API_KEY")
        if not key:
            return f"[Simulated {model}]: No DEEPSEEK_API_KEY configured. Instructions received ({len(system_prompt)} chars).", 0
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                "https://api.deepseek.com/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "messages": messages, "temperature": temperature, "max_tokens": 512},
            )
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"], int(data.get("usage", {}).get("total_tokens", 0))

    if provider == "openai":
        key = api_key or settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY")
        if not key:
            return f"[Simulated {model}]: Add your OpenAI BYOK key in bot settings to test live.", 0
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "messages": messages, "temperature": temperature, "max_tokens": 512},
            )
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"], int(data.get("usage", {}).get("total_tokens", 0))

    if provider == "anthropic":
        key = api_key or settings.ANTHROPIC_API_KEY or os.getenv("ANTHROPIC_API_KEY")
        if not key:
            return f"[Simulated {model}]: Add your Anthropic BYOK key in bot settings to test live.", 0
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                json={
                    "model": model,
                    "system": system_prompt,
                    "messages": [m for m in messages if m["role"] != "system"],
                    "temperature": temperature,
                    "max_tokens": 512,
                },
            )
            r.raise_for_status()
            data = r.json()
            text = data["content"][0]["text"]
            u = data.get("usage", {})
            return text, int(u.get("input_tokens", 0) + u.get("output_tokens", 0))

    if provider == "gemini":
        key = api_key or settings.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
        if not key:
            return f"[Simulated {model}]: Add your Gemini BYOK key in bot settings to test live.", 0
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                json={
                    "contents": [{"parts": [{"text": f"{system_prompt}\n\nUser: {user_msg}"}]}],
                    "generationConfig": {"temperature": temperature, "maxOutputTokens": 512},
                },
            )
            r.raise_for_status()
            data = r.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return text, 0

    raise HTTPException(status_code=400, detail=f"Unsupported LLM provider: {provider}")


@router.post("/{bot_id}/test")
async def test_bot(
    bot_id: int,
    req: TestBotRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    """Sandboxed live test: no real ticket creation, read-only tools, rate-limited."""
    _require_bot_manager(current_member)
    _check_test_rate_limit(current_member.id, current_member.org_id)

    res = await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == current_member.org_id))
    bot = res.scalar_one_or_none()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    start = time.monotonic()
    msg_lower = req.message.lower()
    keywords = [k.strip().lower() for k in (bot.handoff_keywords or "").split(",") if k.strip()]
    matched_kw = next((kw for kw in keywords if kw in msg_lower), None)
    if matched_kw:
        return {
            "reply": f"[Simulated Handoff triggered by keyword '{matched_kw}'] Connecting you to a human agent.",
            "handoffSimulated": True,
            "handoffReason": matched_kw,
            "provider": bot.llm_provider,
            "model": bot.llm_model,
            "latencyMs": int((time.monotonic() - start) * 1000),
            "tokens": 0,
        }

    returning_note = ""
    if req.simulateReturningUser and bot.memory_enabled:
        returning_note = (
            "\nReturning-user simulation: customer previously asked about order #1042 on WhatsApp "
            f"(resumed within {bot.resume_window_days}d window)."
        )

    system_prompt = (
        f"You are {bot.name}, a customer support assistant.\n"
        f"Instructions: {bot.instructions or 'Be concise, polite, and helpful.'}\n"
        "Sandbox mode: do not invent order or personal data."
        f"{returning_note}"
    )
    byok = _decrypt_key(bot.llm_credentials_enc)
    try:
        reply, tokens = await _call_llm(
            bot.llm_provider,
            bot.llm_model,
            bot.temperature,
            byok,
            system_prompt,
            req.history,
            req.message,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"LLM provider error: {exc}") from exc

    return {
        "reply": reply,
        "handoffSimulated": False,
        "handoffReason": None,
        "provider": bot.llm_provider,
        "model": bot.llm_model,
        "latencyMs": int((time.monotonic() - start) * 1000),
        "tokens": tokens,
    }
