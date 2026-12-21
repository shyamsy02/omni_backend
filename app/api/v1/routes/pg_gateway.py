"""Internal FastAPI PostgreSQL gateway for TaskOmni `taskomni` schema.

Allows Next.js `frontend/` to read/write `tvo_*` tables and authenticate users
through FastAPI + PostgreSQL with zero direct DB connections in Next.js and
zero calls to NoCodeBackend.
"""
import datetime
import hmac
import json
import re
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_member, get_db
from app.core.config import settings
from app.core.security import hash_password, verify_password
from app.models.database.foundation import Member, Organization

router = APIRouter(tags=["PostgreSQL Gateway"])

SAFE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$", re.IGNORECASE)

GLOBAL_TABLES = {"tvo_profiles", "tvo_organizations", "tvo_audit_log", "tvo_analytics_settings"}
ALLOWED_TABLES = GLOBAL_TABLES | {
    "tvo_org_members", "tvo_org_invites", "tvo_organization_notes", "tvo_teams", "tvo_team_members",
    "tvo_contacts", "tvo_companies", "tvo_customer_tokens", "tvo_tickets", "tvo_messages",
    "tvo_attachments", "tvo_tags", "tvo_ticket_tags", "tvo_saved_views", "tvo_sla_policies",
    "tvo_sla_events", "tvo_automations", "tvo_automation_runs", "tvo_macros", "tvo_mailboxes",
    "tvo_kb_collections", "tvo_kb_articles", "tvo_kb_feedback", "tvo_chat_sessions",
    "tvo_chat_messages", "tvo_widget_settings", "tvo_csat_responses", "tvo_activity_events",
    "tvo_workspace_settings", "tvo_integrations", "tvo_crm_links", "tvo_integration_scopes",
    "tvo_integration_events", "tvo_webhooks", "tvo_webhook_deliveries", "tvo_sync_queue",
    "tvo_realtime_events", "tvo_presence", "tvo_ai_usage", "tvo_embeddings", "tvo_bots",
    "tvo_bot_sessions", "tvo_agent_skills", "tvo_api_keys", "tvo_identity_keys",
    "tvo_contact_merges", "tvo_context_events", "tvo_context_threads", "tvo_context_summaries",
    "tvo_retention_policies", "tvo_verified_domains", "tvo_tools", "tvo_tool_runs",
}


def _assert_allowed_table(table: str) -> str:
    if table not in ALLOWED_TABLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Table {table} is not allowlisted")
    return _ident(table)


def _require_service_key(x_internal_service_key: str | None = Header(default=None)) -> None:
    if not x_internal_service_key or not hmac.compare_digest(x_internal_service_key, settings.SECRET_KEY):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid service key")


def _ident(name: str) -> str:
    if not SAFE_IDENT.match(name):
        raise HTTPException(status_code=400, detail=f"Invalid SQL identifier: {name}")
    return f'"{name}"'


ISO_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")


def _normalize_val(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if isinstance(v, str) and ISO_DT_RE.match(v.strip()):
        try:
            dt = datetime.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt
        except ValueError:
            pass
    return v


# --- Data Gateway (/api/v1/pg/*) ---

class PgReadRequest(BaseModel):
    query: dict[str, Any] = {}


class PgWriteRequest(BaseModel):
    body: dict[str, Any]
    org_id: int | None = None


INT_FILTER_COLS = {
    "id", "org_id", "session_id", "ticket_id", "contact_id", "assignee_id",
    "team_id", "bot_id", "tool_id", "domain_id", "article_id", "collection_id",
    "message_id", "webhook_id", "integration_id", "profile_id", "mailbox_id",
}


@router.post("/pg/read/{table}", dependencies=[Depends(_require_service_key)])
async def pg_read(table: str, req: PgReadRequest, db: AsyncSession = Depends(get_db)):
    tbl = _assert_allowed_table(table)
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))

    q = dict(req.query)
    raw_limit = int(q.pop("limit", 200) or 200)
    limit = max(1, min(raw_limit, 2000))
    page = max(1, int(q.pop("page", 1) or 1))
    offset = (page - 1) * limit
    sort_raw = str(q.pop("sort", "id") or "id")
    sort_col = _ident(sort_raw) if SAFE_IDENT.match(sort_raw) else '"id"'
    sort_dir = "ASC" if str(q.pop("order", "")).lower() == "asc" else "DESC"

    where_clauses: list[str] = []
    params: dict[str, Any] = {"_limit": limit, "_offset": offset}
    for idx, (k, v) in enumerate(q.items()):
        if v is None or v == "":
            continue
        pname = f"p_{idx}"
        where_clauses.append(f"{_ident(k)} = :{pname}")
        if k in INT_FILTER_COLS and isinstance(v, str) and v.strip().isdigit():
            params[pname] = int(v.strip())
        else:
            params[pname] = v

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    sql = f"SELECT * FROM {tbl} {where_sql} ORDER BY {sort_col} {sort_dir} LIMIT :_limit OFFSET :_offset"

    try:
        res = await db.execute(text(sql), params)
        rows = [dict(r) for r in res.mappings().all()]
        return {"rows": rows}
    except Exception:
        return {"rows": []}


@router.post("/pg/create/{table}", dependencies=[Depends(_require_service_key)])
async def pg_create(table: str, req: PgWriteRequest, db: AsyncSession = Depends(get_db)):
    tbl = _assert_allowed_table(table)
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))

    entries = [(k, _normalize_val(v)) for k, v in req.body.items() if k != "id" and v is not None]
    if not entries:
        return {"id": None}

    cols = ", ".join(_ident(k) for k, _ in entries)
    placeholders = ", ".join(f":p_{i}" for i in range(len(entries)))
    params = {f"p_{i}": v for i, (_, v) in enumerate(entries)}

    sql = f"INSERT INTO {tbl} ({cols}) VALUES ({placeholders}) RETURNING id"
    try:
        res = await db.execute(text(sql), params)
        row = res.first()
        return {"id": row[0] if row else None}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Insert into {table} failed: {exc}") from exc


@router.put("/pg/update/{table}/{row_id}", dependencies=[Depends(_require_service_key)])
async def pg_update(table: str, row_id: int, req: PgWriteRequest, db: AsyncSession = Depends(get_db)):
    tbl = _assert_allowed_table(table)
    if table not in GLOBAL_TABLES and req.org_id is None:
        raise HTTPException(status_code=400, detail="org_id is required for tenant table updates")
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))

    entries = [(k, _normalize_val(v)) for k, v in req.body.items() if k != "id" and v is not None]
    if not entries:
        return {"ok": True}

    sets = ", ".join(f"{_ident(k)} = :p_{i}" for i, (k, _) in enumerate(entries))
    params: dict[str, Any] = {f"p_{i}": v for i, (_, v) in enumerate(entries)}
    params["_id"] = row_id

    if table not in GLOBAL_TABLES:
        params["_org_id"] = req.org_id
        sql = f"UPDATE {tbl} SET {sets} WHERE id = :_id AND org_id = :_org_id"
    else:
        sql = f"UPDATE {tbl} SET {sets} WHERE id = :_id"

    res = await db.execute(text(sql), params)
    return {"ok": (res.rowcount or 0) > 0}


@router.delete("/pg/delete/{table}/{row_id}", dependencies=[Depends(_require_service_key)])
async def pg_delete(
    table: str,
    row_id: int,
    org_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    tbl = _assert_allowed_table(table)
    if table not in GLOBAL_TABLES and org_id is None:
        raise HTTPException(status_code=400, detail="org_id is required for tenant table deletes")
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    if table not in GLOBAL_TABLES:
        res = await db.execute(
            text(f"DELETE FROM {tbl} WHERE id = :_id AND org_id = :_org_id"),
            {"_id": row_id, "_org_id": org_id},
        )
    else:
        res = await db.execute(text(f"DELETE FROM {tbl} WHERE id = :_id"), {"_id": row_id})
    return {"ok": (res.rowcount or 0) > 0}


# --- Dedicated Secure Domain Delete Endpoints (/api/v1/pg-domain/*) ---

async def _resolve_tvo_org_id(member: Member, db: AsyncSession) -> int:
    org_res = await db.execute(select(Organization).where(Organization.id == member.org_id))
    org = org_res.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    tvo_org_id = (
        await db.execute(text("SELECT id FROM tvo_organizations WHERE slug = :s LIMIT 1"), {"s": org.slug})
    ).scalar()
    if tvo_org_id is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return int(tvo_org_id)


@router.delete("/pg-domain/contacts/{contact_id}")
async def delete_contact_secure(
    contact_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    if current_member.role not in ("owner", "admin", "supervisor"):
        raise HTTPException(status_code=403, detail="Only owners, admins, or supervisors can delete contacts")
    org_id = await _resolve_tvo_org_id(current_member, db)
    res = await db.execute(
        text("DELETE FROM tvo_contacts WHERE id = :id AND org_id = :oid"),
        {"id": contact_id, "oid": org_id},
    )
    if (res.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Contact not found")
    await db.execute(
        text(
            "INSERT INTO tvo_audit_log (org_id, actor_user_id, actor_type, action, entity_type, entity_id) "
            "VALUES (:oid, :actor, 'user', 'contact.deleted', 'tvo_contacts', :eid)"
        ),
        {"oid": org_id, "actor": current_member.email, "eid": contact_id},
    )
    return {"ok": True}


@router.delete("/pg-domain/tickets/{ticket_id}")
async def delete_ticket_secure(
    ticket_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    if current_member.role not in ("owner", "admin", "supervisor"):
        raise HTTPException(status_code=403, detail="Only owners, admins, or supervisors can delete tickets")
    org_id = await _resolve_tvo_org_id(current_member, db)
    exists = (
        await db.execute(
            text("SELECT id FROM tvo_tickets WHERE id = :id AND org_id = :oid"),
            {"id": ticket_id, "oid": org_id},
        )
    ).first()
    if not exists:
        raise HTTPException(status_code=404, detail="Ticket not found")
    await db.execute(
        text("DELETE FROM tvo_messages WHERE ticket_id = :id AND org_id = :oid"),
        {"id": ticket_id, "oid": org_id},
    )
    await db.execute(
        text("DELETE FROM tvo_tickets WHERE id = :id AND org_id = :oid"),
        {"id": ticket_id, "oid": org_id},
    )
    await db.execute(
        text(
            "INSERT INTO tvo_audit_log (org_id, actor_user_id, actor_type, action, entity_type, entity_id) "
            "VALUES (:oid, :actor, 'user', 'ticket.deleted', 'tvo_tickets', :eid)"
        ),
        {"oid": org_id, "actor": current_member.email, "eid": ticket_id},
    )
    return {"ok": True}


# --- Auth Gateway (/api/v1/pg-auth/*) ---

class SignUpRequest(BaseModel):
    email: str
    password: str
    name: str | None = None
    is_platform_admin: bool = False


class SignInRequest(BaseModel):
    email: str
    password: str


class TokenRequest(BaseModel):
    token: str


class AccountUpdateRequest(BaseModel):
    user_id: str
    name: str | None = None
    revoke_sessions: bool = False


@router.post("/pg-auth/sign-up", dependencies=[Depends(_require_service_key)])
async def pg_sign_up(req: SignUpRequest, db: AsyncSession = Depends(get_db)):
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    email = req.email.strip().lower()
    if "@" not in email or len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Valid email and password (min 6 chars) required")

    existing = await db.execute(
        text("SELECT id FROM tvo_auth_users WHERE lower(email) = :e"), {"e": email}
    )
    if existing.first():
        raise HTTPException(status_code=400, detail="An account with this email already exists")

    user_id = str(uuid.uuid4())
    display_name = (req.name or "").strip() or email.split("@")[0]
    pw_hash = hash_password(req.password)

    await db.execute(
        text(
            "INSERT INTO tvo_auth_users (id, email, name, password_hash) VALUES (:id, :e, :n, :p)"
        ),
        {"id": user_id, "e": email, "n": display_name, "p": pw_hash},
    )

    org_res = await db.execute(text("SELECT id FROM tvo_organizations ORDER BY id ASC LIMIT 1"))
    org_id = org_res.scalar()

    has_owner = False
    if org_id:
        own_res = await db.execute(
            text("SELECT count(*) FROM tvo_org_members WHERE org_id = :oid AND role = 'owner'"),
            {"oid": org_id},
        )
        has_owner = (own_res.scalar() or 0) > 0

    role = "owner" if (req.is_platform_admin or not has_owner) else "agent"
    platform_role = "platform_admin" if req.is_platform_admin else "none"

    prof_res = await db.execute(
        text(
            """
            INSERT INTO tvo_profiles (user_id, email, full_name, role, platform_role, status)
            VALUES (:uid, :e, :n, :r, :pr, 'active')
            ON CONFLICT (lower(email)) DO UPDATE SET user_id = EXCLUDED.user_id, role = EXCLUDED.role
            RETURNING id
            """
        ),
        {"uid": user_id, "e": email, "n": display_name, "r": role, "pr": platform_role},
    )
    profile_id = prof_res.scalar()

    if org_id:
        await db.execute(
            text(
                """
                INSERT INTO tvo_org_members (org_id, profile_id, user_id, role, status)
                VALUES (:oid, :pid, :uid, :r, 'active')
                ON CONFLICT (org_id, user_id) DO NOTHING
                """
            ),
            {"oid": org_id, "pid": profile_id, "uid": user_id, "r": role},
        )

    token = secrets.token_hex(32)
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)
    await db.execute(
        text("INSERT INTO tvo_auth_sessions (token, user_id, expires_at) VALUES (:t, :u, :exp)"),
        {"t": token, "u": user_id, "exp": expires_at},
    )
    return {"user": {"id": user_id, "email": email, "name": display_name}, "token": token, "expiresAt": expires_at.isoformat()}


@router.post("/pg-auth/sign-in", dependencies=[Depends(_require_service_key)])
async def pg_sign_in(req: SignInRequest, db: AsyncSession = Depends(get_db)):
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    email = req.email.strip().lower()
    res = await db.execute(
        text("SELECT id, email, name, password_hash FROM tvo_auth_users WHERE lower(email) = :e LIMIT 1"),
        {"e": email},
    )
    row = res.mappings().first()
    if not row or not verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = secrets.token_hex(32)
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)
    await db.execute(
        text("INSERT INTO tvo_auth_sessions (token, user_id, expires_at) VALUES (:t, :u, :exp)"),
        {"t": token, "u": row["id"], "exp": expires_at},
    )
    return {
        "user": {"id": row["id"], "email": row["email"], "name": row["name"]},
        "token": token,
        "expiresAt": expires_at.isoformat(),
    }


@router.post("/pg-auth/get-session", dependencies=[Depends(_require_service_key)])
async def pg_get_session(req: TokenRequest, db: AsyncSession = Depends(get_db)):
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    res = await db.execute(
        text(
            """
            SELECT u.id, u.email, u.name
            FROM tvo_auth_sessions s
            JOIN tvo_auth_users u ON u.id = s.user_id
            WHERE s.token = :t AND s.expires_at > now()
            LIMIT 1
            """
        ),
        {"t": req.token},
    )
    row = res.mappings().first()
    if not row:
        return {"user": None}
    return {"user": {"id": row["id"], "email": row["email"], "name": row["name"]}}


@router.post("/pg-auth/sign-out", dependencies=[Depends(_require_service_key)])
async def pg_sign_out(req: TokenRequest, db: AsyncSession = Depends(get_db)):
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    await db.execute(text("DELETE FROM tvo_auth_sessions WHERE token = :t"), {"t": req.token})
    return {"success": True}


@router.post("/pg-auth/account", dependencies=[Depends(_require_service_key)])
async def pg_account_update(req: AccountUpdateRequest, db: AsyncSession = Depends(get_db)):
    await db.execute(text("SET LOCAL search_path TO taskomni, public"))
    if req.name and req.name.strip():
        clean = req.name.strip()
        await db.execute(text("UPDATE tvo_auth_users SET name = :n WHERE id = :u"), {"n": clean, "u": req.user_id})
        await db.execute(text("UPDATE tvo_profiles SET full_name = :n WHERE user_id = :u"), {"n": clean, "u": req.user_id})
    if req.revoke_sessions:
        await db.execute(text("DELETE FROM tvo_auth_sessions WHERE user_id = :u"), {"u": req.user_id})
    return {"ok": True}
