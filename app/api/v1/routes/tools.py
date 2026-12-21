"""FastAPI routes for Domain Verification and Tools Module (PostgreSQL + RLS)."""
import base64
import datetime
import hashlib
import json
import re
import secrets
import time
import uuid
from typing import Literal
from urllib.parse import quote

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_member, get_db
from app.core.config import settings
from app.models.database.foundation import Member
from app.models.database.integrations import Integration
from app.models.database.tools import Tool, ToolRun, VerifiedDomain
from app.services.tools_ssrf import (
    assert_safe_https_url,
    is_shared_hosting_domain,
    normalize_hostname,
    safe_https_request,
)

router = APIRouter(tags=["Tools & Verified Domains"])

VENDOR_HOST_KINDS = {"hubspot", "salesforce", "freshdesk"}


def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt_creds(creds: dict[str, str] | None) -> str | None:
    if not creds:
        return None
    return _fernet().encrypt(json.dumps(creds).encode("utf-8")).decode("utf-8")


def _decrypt_creds(token: str | None) -> dict[str, str]:
    if not token:
        return {}
    try:
        return json.loads(_fernet().decrypt(token.encode("utf-8")).decode("utf-8"))
    except Exception:
        return {}


def _require_admin(member: Member) -> None:
    if member.role not in ("owner", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin or owner role required")


def _is_allowed_vendor_host(kind: str, host: str) -> bool:
    if kind == "hubspot":
        return host == "api.hubapi.com"
    if kind == "salesforce":
        return host.endswith(".my.salesforce.com") and len(host) > len(".my.salesforce.com")
    if kind == "freshdesk":
        return host.endswith(".freshdesk.com") and len(host) > len(".freshdesk.com")
    if kind == "shopify":
        return host.endswith(".myshopify.com") and len(host) > len(".myshopify.com")
    return False


# --- Schemas ---

class RegisterDomainRequest(BaseModel):
    domain: str = Field(min_length=3, max_length=255)
    method: Literal["dns_txt", "well_known_http", "store_handshake"] = "dns_txt"


class ValidateStoreRequest(BaseModel):
    kind: Literal["shopify", "woocommerce"]
    domain: str = Field(min_length=3, max_length=255)
    admin_token: str | None = None
    consumer_key: str | None = None
    consumer_secret: str | None = None


class ActionDef(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path_template: str = Field(min_length=1, max_length=300)
    risk: Literal["read", "write"] = "read"
    requires_confirmation: bool = False
    requires_customer_match: bool = True
    response_allowlist: list[str] = Field(min_length=1, max_length=50)


class CreateToolRequest(BaseModel):
    kind: Literal["shopify", "woocommerce", "hubspot", "salesforce", "freshdesk", "custom_api"]
    name: str = Field(min_length=2, max_length=120)
    base_url: str
    domain_id: int | None = None
    integration_id: int | None = None
    auth_type: Literal["bearer", "api_key", "basic", "oauth2", "integration_ref", "none"] = "none"
    credentials: dict[str, str] | None = None
    actions: list[ActionDef] = Field(min_length=1, max_length=25)
    scopes: list[Literal["bot", "agent", "automation"]] = ["bot", "agent"]
    rate_limit_per_min: int = Field(default=30, ge=1, le=600)


class ToggleToolRequest(BaseModel):
    enabled: bool


class TestToolRequest(BaseModel):
    action: str
    params: dict[str, str | int | bool] = Field(default_factory=dict)


# --- Domain Routes ---

@router.get("/domains")
async def list_domains(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(VerifiedDomain)
        .where(VerifiedDomain.org_id == current_member.org_id)
        .order_by(VerifiedDomain.id.desc())
    )
    return {"domains": res.scalars().all()}


@router.post("/domains", status_code=status.HTTP_201_CREATED)
async def register_domain(
    req: RegisterDomainRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    domain = normalize_hostname(req.domain)
    if "." not in domain:
        raise HTTPException(status_code=400, detail="Domain must be a valid hostname")
    if req.method == "well_known_http" and is_shared_hosting_domain(domain):
        raise HTTPException(
            status_code=400,
            detail="Shared hosting domains cannot use .well-known verification; use DNS TXT",
        )

    token = f"tvo-verify={secrets.token_hex(24)}"
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)

    res = await db.execute(
        select(VerifiedDomain).where(
            VerifiedDomain.org_id == current_member.org_id,
            VerifiedDomain.domain == domain,
        )
    )
    existing = res.scalar_one_or_none()
    if existing:
        if existing.status == "verified" and existing.method == req.method:
            return {"domain": existing}
        existing.method = req.method
        existing.token = token
        existing.status = "pending"
        existing.expires_at = expires_at
        existing.last_error = None
        await db.flush()
        return {"domain": existing}

    row = VerifiedDomain(
        org_id=current_member.org_id,
        domain=domain,
        method=req.method,
        token=token,
        status="pending",
        expires_at=expires_at,
        created_by=current_member.id,
    )
    db.add(row)
    await db.flush()
    return {"domain": row}


@router.post("/domains/{domain_id}/verify")
async def verify_domain(
    domain_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    res = await db.execute(
        select(VerifiedDomain).where(
            VerifiedDomain.id == domain_id,
            VerifiedDomain.org_id == current_member.org_id,
        )
    )
    row = res.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")

    now = datetime.datetime.now(datetime.timezone.utc)
    if row.status == "pending" and row.expires_at and row.expires_at < now:
        row.status = "failed"
        row.last_checked_at = now
        row.last_error = "Pending verification token expired"
        await db.flush()
        raise HTTPException(status_code=400, detail="Verification token expired; regenerate")

    try:
        if row.method == "well_known_http":
            if is_shared_hosting_domain(row.domain):
                raise HTTPException(status_code=400, detail="Shared hosting not allowed for .well-known")
            code, body = await safe_https_request(
                f"https://{row.domain}/.well-known/taskomni-verify.txt",
                allow_redirects=True,
                expected_host=row.domain,
            )
            if not (200 <= code < 300):
                raise ValueError(f"Verification file returned HTTP {code}")
            if row.token not in [line.strip() for line in body.splitlines()]:
                raise ValueError("Verification file did not contain the expected token")
        elif row.method == "dns_txt":
            # Note: Python stdlib has no async TXT resolver; use dnspython if installed or instruct
            raise ValueError("DNS TXT verification requires dnspython or use HTTPS .well-known")
        else:
            raise ValueError("Use /domains/validate-store for store handshake")

        row.status = "verified"
        row.verified_at = now
        row.last_checked_at = now
        row.last_error = None
    except Exception as exc:
        row.status = "failed"
        row.last_checked_at = now
        row.last_error = str(exc)[:500]

    await db.flush()
    return {"domain": row}


@router.post("/domains/validate-store")
async def validate_store(
    req: ValidateStoreRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    host = normalize_hostname(req.domain)

    if req.kind == "shopify":
        if not _is_allowed_vendor_host("shopify", host):
            raise HTTPException(status_code=400, detail="Shopify domain must end with .myshopify.com")
        code, _ = await safe_https_request(
            f"https://{host}/admin/api/2024-10/shop.json",
            headers={"X-Shopify-Access-Token": req.admin_token or ""},
            expected_host=host,
        )
        if not (200 <= code < 300):
            raise HTTPException(status_code=400, detail=f"Shopify rejected the token ({code})")
    else:
        raw = f"{req.consumer_key or ''}:{req.consumer_secret or ''}".encode("utf-8")
        b64 = base64.b64encode(raw).decode("ascii")
        code, _ = await safe_https_request(
            f"https://{host}/wp-json/wc/v3/system_status",
            headers={"Authorization": f"Basic {b64}"},
            expected_host=host,
        )
        if not (200 <= code < 300):
            raise HTTPException(status_code=400, detail=f"WooCommerce rejected credentials ({code})")

    now = datetime.datetime.now(datetime.timezone.utc)
    res = await db.execute(
        select(VerifiedDomain).where(
            VerifiedDomain.org_id == current_member.org_id,
            VerifiedDomain.domain == host,
        )
    )
    row = res.scalar_one_or_none()
    if row:
        row.method = "store_handshake"
        row.status = "verified"
        row.verified_at = now
        row.last_checked_at = now
        row.last_error = None
    else:
        row = VerifiedDomain(
            org_id=current_member.org_id,
            domain=host,
            method="store_handshake",
            token=f"tvo-verify={secrets.token_hex(16)}",
            status="verified",
            verified_at=now,
            last_checked_at=now,
            created_by=current_member.id,
        )
        db.add(row)
    await db.flush()
    return {"domain": row}


@router.delete("/domains/{domain_id}")
async def revoke_domain(
    domain_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    res = await db.execute(
        select(VerifiedDomain).where(
            VerifiedDomain.id == domain_id,
            VerifiedDomain.org_id == current_member.org_id,
        )
    )
    row = res.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Domain not found")

    row.status = "revoked"
    row.last_checked_at = datetime.datetime.now(datetime.timezone.utc)

    tools_res = await db.execute(
        select(Tool).where(Tool.org_id == current_member.org_id, Tool.domain_id == domain_id)
    )
    for t in tools_res.scalars().all():
        t.is_enabled = False
    await db.flush()
    return {"ok": True}


# --- Tool Routes ---

def _tool_view(tool: Tool, domain: VerifiedDomain | None) -> dict:
    return {
        "id": tool.id,
        "kind": tool.kind,
        "name": tool.name,
        "slug": tool.slug,
        "base_url": tool.base_url,
        "auth_type": tool.auth_type,
        "has_credentials": bool(tool.credentials_enc or tool.integration_id),
        "is_enabled": tool.is_enabled,
        "actions": tool.actions,
        "scopes": tool.scopes,
        "domain_id": tool.domain_id,
        "domain_status": domain.status if domain else ("vendor_allowlist" if tool.kind in VENDOR_HOST_KINDS else None),
        "domain_name": domain.domain if domain else None,
    }


@router.get("/tools")
async def list_tools(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    tools_res = await db.execute(
        select(Tool).where(Tool.org_id == current_member.org_id).order_by(Tool.id.desc())
    )
    dom_res = await db.execute(
        select(VerifiedDomain).where(VerifiedDomain.org_id == current_member.org_id)
    )
    dom_map = {d.id: d for d in dom_res.scalars().all()}
    return {"tools": [_tool_view(t, dom_map.get(t.domain_id)) for t in tools_res.scalars().all()]}


@router.post("/tools", status_code=status.HTTP_201_CREATED)
async def create_tool(
    req: CreateToolRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    parsed = assert_safe_https_url(req.base_url)
    host = normalize_hostname(parsed.hostname or "")

    domain: VerifiedDomain | None = None
    if req.kind in VENDOR_HOST_KINDS:
        if not _is_allowed_vendor_host(req.kind, host):
            raise HTTPException(status_code=400, detail=f"Host {host} is not on the {req.kind} vendor allowlist")
    elif req.domain_id:
        dom_res = await db.execute(
            select(VerifiedDomain).where(
                VerifiedDomain.id == req.domain_id,
                VerifiedDomain.org_id == current_member.org_id,
            )
        )
        domain = dom_res.scalar_one_or_none()
        if not domain or domain.domain != host:
            raise HTTPException(status_code=400, detail="Referenced verified domain does not match base_url")
    elif req.kind == "custom_api":
        raise HTTPException(status_code=400, detail="Custom API tools require a domain_id")

    slug = re.sub(r"[^a-z0-9]+", "-", req.name.lower()).strip("-")[:80] or "tool"
    creds_enc = _encrypt_creds(req.credentials) if req.kind == "custom_api" else None

    tool = Tool(
        org_id=current_member.org_id,
        domain_id=req.domain_id,
        integration_id=None if req.kind == "custom_api" else req.integration_id,
        kind=req.kind,
        name=req.name,
        slug=slug,
        base_url=f"https://{host}",
        auth_type=req.auth_type if req.kind == "custom_api" else "integration_ref",
        credentials_enc=creds_enc,
        actions=[a.model_dump() for a in req.actions],
        scopes=req.scopes,
        is_enabled=False,
        rate_limit_per_min=req.rate_limit_per_min,
        created_by=current_member.id,
    )
    db.add(tool)
    await db.flush()
    return {"tool": _tool_view(tool, domain)}


@router.post("/tools/{tool_id}/toggle")
async def toggle_tool(
    tool_id: int,
    req: ToggleToolRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    res = await db.execute(select(Tool).where(Tool.id == tool_id, Tool.org_id == current_member.org_id))
    tool = res.scalar_one_or_none()
    if not tool:
        raise HTTPException(status_code=404, detail="Tool not found")

    domain: VerifiedDomain | None = None
    if tool.domain_id:
        d_res = await db.execute(
            select(VerifiedDomain).where(
                VerifiedDomain.id == tool.domain_id,
                VerifiedDomain.org_id == current_member.org_id,
            )
        )
        domain = d_res.scalar_one_or_none()

    if req.enabled:
        host = normalize_hostname(assert_safe_https_url(tool.base_url).hostname or "")
        if tool.kind in VENDOR_HOST_KINDS:
            if not _is_allowed_vendor_host(tool.kind, host):
                raise HTTPException(status_code=403, detail="Host not on vendor allowlist")
        elif not domain or domain.status != "verified" or domain.domain != host:
            raise HTTPException(status_code=403, detail="Domain must be verified before enabling this tool")

    tool.is_enabled = req.enabled
    await db.flush()
    return {"tool": _tool_view(tool, domain)}


@router.delete("/tools/{tool_id}")
async def delete_tool(
    tool_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    res = await db.execute(select(Tool).where(Tool.id == tool_id, Tool.org_id == current_member.org_id))
    tool = res.scalar_one_or_none()
    if not tool:
        raise HTTPException(status_code=404, detail="Tool not found")
    await db.delete(tool)
    await db.flush()
    return {"ok": True}


@router.post("/tools/{tool_id}/test")
async def test_tool(
    tool_id: int,
    req: TestToolRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_member)
    request_id = str(uuid.uuid4())
    start = time.monotonic()

    res = await db.execute(select(Tool).where(Tool.id == tool_id, Tool.org_id == current_member.org_id))
    tool = res.scalar_one_or_none()
    if not tool:
        raise HTTPException(status_code=404, detail="Tool not found")

    action = next((a for a in tool.actions if a.get("name") == req.action), None)
    if not action:
        raise HTTPException(status_code=400, detail="Unknown action")
    if action.get("risk") != "read":
        raise HTTPException(status_code=403, detail="Test is restricted to read-only actions")

    host = normalize_hostname(assert_safe_https_url(tool.base_url).hostname or "")
    if tool.kind not in VENDOR_HOST_KINDS:
        d_res = await db.execute(
            select(VerifiedDomain).where(
                VerifiedDomain.id == tool.domain_id,
                VerifiedDomain.org_id == current_member.org_id,
            )
        )
        domain = d_res.scalar_one_or_none()
        if not domain or domain.status != "verified" or domain.domain != host:
            raise HTTPException(status_code=403, detail="Domain is not verified")

    path_template: str = action.get("path_template", "/")
    for k, v in req.params.items():
        s = str(v).strip()
        if ".." in s or "/" in s or "\\" in s:
            raise HTTPException(status_code=400, detail=f"Invalid parameter value for {k}")
        path_template = path_template.replace(f"{{{k}}}", quote(s, safe=""))

    creds = _decrypt_creds(tool.credentials_enc)
    headers: dict[str, str] = {"Accept": "application/json"}
    if tool.auth_type == "bearer" and creds.get("token"):
        headers["Authorization"] = f"Bearer {creds['token']}"

    code, body = await safe_https_request(
        f"{tool.base_url}{path_template}",
        method=action.get("method", "GET"),
        headers=headers,
        expected_host=host,
    )
    latency_ms = int((time.monotonic() - start) * 1000)

    db.add(
        ToolRun(
            org_id=current_member.org_id,
            tool_id=tool.id,
            request_id=request_id,
            actor_type="test",
            action_name=req.action,
            status="ok" if 200 <= code < 300 else "error",
            latency_ms=latency_ms,
            error=None if 200 <= code < 300 else f"HTTP {code}",
            created_by=current_member.id,
        )
    )
    await db.flush()
    return {"ok": 200 <= code < 300, "status": code, "data": body[:1000], "requestId": request_id}


@router.get("/tools/runs")
async def list_tool_runs(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(ToolRun)
        .where(ToolRun.org_id == current_member.org_id)
        .order_by(ToolRun.id.desc())
        .limit(100)
    )
    return {"runs": res.scalars().all()}
