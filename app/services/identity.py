"""E.164 phone normalization, masking, hashed OTP linking, and verified/unverified gating."""
import datetime
import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.database.continuity import (
    ContactIdentity,
    ContinuityContact,
    ContinuityConversation,
    OtpChallenge,
)

E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
_OTP_RATE_LIMIT: dict[str, list[float]] = defaultdict(list)


def normalize_phone_e164(raw: str, default_country_code: str = "91") -> str:
    """Normalizes phone variants into strict E.164 (`+919876543210`)."""
    cleaned = re.sub(r"[\s\-().]", "", raw.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if not cleaned.startswith("+"):
        digits = re.sub(r"\D", "", cleaned)
        if len(digits) == 10:
            cleaned = f"+{default_country_code}{digits}"
        elif len(digits) > 10 and digits.startswith(default_country_code):
            cleaned = f"+{digits}"
        else:
            cleaned = f"+{digits}"
    if not E164_RE.match(cleaned):
        raise HTTPException(status_code=400, detail="Invalid phone number format")
    return cleaned


def mask_phone(phone_e164: str | None) -> str | None:
    """Masks phone for UI & logs, e.g. `+919876543210` -> `+91 98XXX XXX10`."""
    if not phone_e164:
        return None
    p = phone_e164.strip()
    if len(p) <= 6:
        return "***"
    cc = p[:3] if p.startswith("+") and len(p) >= 12 else p[:2]
    rest = p[len(cc):]
    if len(rest) <= 4:
        return f"{cc} XXXX"
    return f"{cc} {rest[:2]}XXX XXX{rest[-2:]}"


def _hash_otp(phone_e164: str, code: str) -> str:
    return hmac.new(
        settings.API_KEY_PEPPER.encode("utf-8"),
        f"{phone_e164}:{code}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _check_otp_rate_limit(key: str, limit: int = 5, window_sec: int = 900) -> None:
    now = time.time()
    hits = [t for t in _OTP_RATE_LIMIT[key] if now - t < window_sec]
    if len(hits) >= limit:
        raise HTTPException(status_code=429, detail="Too many OTP requests; try again later")
    hits.append(now)
    _OTP_RATE_LIMIT[key] = hits


def can_access_personal_data(identity: ContactIdentity | None) -> bool:
    """Strict gate: unverified identities may never read private history, orders, or PII."""
    return identity is not None and identity.verified_at is not None


async def request_otp(
    db: AsyncSession,
    *,
    org_id: int,
    raw_phone: str,
    contact_id: int | None = None,
    client_ip: str | None = None,
) -> tuple[OtpChallenge, str]:
    """Creates a 6-digit hashed OTP challenge (10-min expiry, rate-limited). Never logs OTP."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
    phone = normalize_phone_e164(raw_phone)
    _check_otp_rate_limit(f"phone:{org_id}:{phone}")
    if client_ip:
        _check_otp_rate_limit(f"ip:{org_id}:{client_ip}", limit=15)

    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=OTP_TTL_MINUTES)
    challenge = OtpChallenge(
        org_id=org_id,
        contact_id=contact_id,
        phone_e164=phone,
        otp_hash=_hash_otp(phone, code),
        attempts=0,
        expires_at=expires_at,
    )
    db.add(challenge)
    await db.flush()
    return challenge, code


async def verify_otp_and_link(
    db: AsyncSession,
    *,
    org_id: int,
    channel: str,
    external_id: str,
    raw_phone: str,
    otp_code: str,
) -> tuple[ContinuityContact, ContactIdentity]:
    """Verifies OTP (expiry, max 5 attempts, single-use) and links channel identity to verified contact."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
    phone = normalize_phone_e164(raw_phone)
    now = datetime.datetime.now(datetime.timezone.utc)

    challenge = (
        await db.execute(
            select(OtpChallenge)
            .where(
                OtpChallenge.org_id == org_id,
                OtpChallenge.phone_e164 == phone,
                OtpChallenge.used_at.is_(None),
            )
            .order_by(OtpChallenge.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if not challenge:
        raise HTTPException(status_code=400, detail="No active OTP challenge found")
    if challenge.expires_at < now:
        raise HTTPException(status_code=400, detail="OTP has expired")
    if challenge.attempts >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Maximum OTP attempts exceeded")

    expected_hash = _hash_otp(phone, otp_code.strip())
    if not hmac.compare_digest(challenge.otp_hash, expected_hash):
        challenge.attempts += 1
        await db.flush()
        raise HTTPException(status_code=400, detail="Invalid OTP code")

    # Single-use burn
    challenge.used_at = now
    await db.flush()

    # Find existing verified contact by phone_e164 or create/update
    target_contact = (
        await db.execute(
            select(ContinuityContact).where(
                ContinuityContact.org_id == org_id,
                ContinuityContact.phone_e164 == phone,
                ContinuityContact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    identity = (
        await db.execute(
            select(ContactIdentity).where(
                ContactIdentity.org_id == org_id,
                ContactIdentity.channel == channel,
                ContactIdentity.external_id == external_id,
            )
        )
    ).scalar_one_or_none()

    if target_contact is None:
        if identity:
            target_contact = (
                await db.execute(
                    select(ContinuityContact).where(
                        ContinuityContact.id == identity.contact_id,
                        ContinuityContact.org_id == org_id,
                    )
                )
            ).scalar_one()
            target_contact.phone_e164 = phone
        else:
            target_contact = ContinuityContact(org_id=org_id, phone_e164=phone)
            db.add(target_contact)
        await db.flush()

    if identity:
        old_contact_id = identity.contact_id
        identity.contact_id = target_contact.id
        identity.verified_at = now
        if old_contact_id != target_contact.id:
            # Move conversations from anonymous contact to verified target_contact
            convs = (
                await db.execute(
                    select(ContinuityConversation).where(
                        ContinuityConversation.org_id == org_id,
                        ContinuityConversation.contact_id == old_contact_id,
                    )
                )
            ).scalars().all()
            for c in convs:
                c.contact_id = target_contact.id
    else:
        identity = ContactIdentity(
            org_id=org_id,
            contact_id=target_contact.id,
            channel=channel,
            external_id=external_id,
            verified_at=now,
        )
        db.add(identity)

    await db.flush()
    return target_contact, identity


def filter_context_for_identity(context: dict, identity: ContactIdentity | None) -> dict:
    """Enforces unverified vs verified disclosure: unverified gets name-only greeting, zero private history."""
    if can_access_personal_data(identity):
        return {**context, "verified": True}
    return {
        "memoryEnabled": context.get("memoryEnabled", True),
        "verified": False,
        "contactName": context.get("contactName"),
        "lastChannel": context.get("lastChannel"),
        "pendingIssue": None,
        "summary": None,
        "messages": [],
    }
