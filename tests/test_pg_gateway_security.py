import pytest
from fastapi import HTTPException
from app.api.v1.routes.pg_gateway import (
    ALLOWED_TABLES,
    _assert_allowed_table,
    pg_delete,
    pg_update,
    PgWriteRequest,
)


def test_unlisted_and_auth_tables_are_rejected():
    assert "tvo_auth_users" not in ALLOWED_TABLES
    assert "tvo_auth_sessions" not in ALLOWED_TABLES
    with pytest.raises(HTTPException) as exc:
        _assert_allowed_table("tvo_auth_users")
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_pg_delete_and_update_require_org_id_for_tenant_tables():
    with pytest.raises(HTTPException) as del_exc:
        await pg_delete("tvo_tickets", 1, org_id=None, db=None)  # type: ignore[arg-type]
    assert del_exc.value.status_code == 400

    with pytest.raises(HTTPException) as upd_exc:
        await pg_update("tvo_contacts", 1, PgWriteRequest(body={"name": "X"}, org_id=None), db=None)  # type: ignore[arg-type]
    assert upd_exc.value.status_code == 400
