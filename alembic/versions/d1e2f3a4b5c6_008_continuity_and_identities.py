"""008_continuity_and_identities

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-18 16:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d1e2f3a4b5c6"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS taskomni;")

    # 1. Bot continuity settings on `bots`
    op.add_column("bots", sa.Column("memory_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False))
    op.add_column("bots", sa.Column("resume_window_days", sa.Integer(), server_default="7", nullable=False))
    op.add_column("bots", sa.Column("require_otp_for_linking", sa.Boolean(), server_default=sa.text("true"), nullable=False))

    # 2. taskomni.contacts
    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("phone_e164", sa.String(length=32), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="taskomni",
    )
    op.create_index("ix_taskomni_contacts_org_id", "contacts", ["org_id"], unique=False, schema="taskomni")
    op.create_index(
        "uq_taskomni_contacts_org_phone",
        "contacts",
        ["org_id", "phone_e164"],
        unique=True,
        schema="taskomni",
        postgresql_where=sa.text("phone_e164 IS NOT NULL AND deleted_at IS NULL"),
    )

    # 3. taskomni.contact_identities
    op.create_table(
        "contact_identities",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["contact_id"], ["taskomni.contacts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "channel", "external_id", name="uq_taskomni_identity_org_chan_ext"),
        schema="taskomni",
    )
    op.create_index("ix_taskomni_identities_org_id", "contact_identities", ["org_id"], unique=False, schema="taskomni")
    op.create_index("ix_taskomni_identities_contact_id", "contact_identities", ["contact_id"], unique=False, schema="taskomni")

    # 4. taskomni.conversations
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("bot_id", sa.Integer(), nullable=True),
        sa.Column("contact_id", sa.Integer(), nullable=True),
        sa.Column("channel", sa.String(length=32), server_default="web", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="open", nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("summary_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["contact_id"], ["taskomni.contacts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        schema="taskomni",
    )
    op.create_index("ix_taskomni_conversations_org_id", "conversations", ["org_id"], unique=False, schema="taskomni")
    op.create_index("ix_taskomni_conversations_contact_id", "conversations", ["contact_id"], unique=False, schema="taskomni")

    # 5. taskomni.messages
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("channel", sa.String(length=32), server_default="web", nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["taskomni.conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        schema="taskomni",
    )
    op.create_index("ix_taskomni_messages_org_id", "messages", ["org_id"], unique=False, schema="taskomni")
    op.create_index("ix_taskomni_messages_conv_id", "messages", ["conversation_id"], unique=False, schema="taskomni")
    op.create_index(
        "uq_taskomni_messages_idempotency",
        "messages",
        ["org_id", "conversation_id", "idempotency_key"],
        unique=True,
        schema="taskomni",
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # 6. taskomni.otp_challenges
    op.create_table(
        "otp_challenges",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=True),
        sa.Column("phone_e164", sa.String(length=32), nullable=False),
        sa.Column("otp_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="taskomni",
    )
    op.create_index("ix_taskomni_otp_org_id", "otp_challenges", ["org_id"], unique=False, schema="taskomni")
    op.create_index("ix_taskomni_otp_phone", "otp_challenges", ["phone_e164"], unique=False, schema="taskomni")

    # 7. Backfill existing tvo_chat_sessions into taskomni.conversations with contact_id = NULL
    op.execute("""
        INSERT INTO taskomni.conversations (org_id, bot_id, contact_id, channel, status, last_message_at, created_at, updated_at)
        SELECT
            org_id,
            bot_id,
            NULL,
            'web',
            CASE WHEN status = 'active' THEN 'open' ELSE 'closed' END,
            COALESCE(started_at, created_at),
            created_at,
            updated_at
        FROM taskomni.tvo_chat_sessions
        WHERE NOT EXISTS (SELECT 1 FROM taskomni.conversations);
    """)

    # 8. RLS on all 5 taskomni continuity tables (after backfill)
    for table in ("contacts", "contact_identities", "conversations", "messages", "otp_challenges"):
        op.execute(f"ALTER TABLE taskomni.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE taskomni.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON taskomni.{table}
            USING (org_id = NULLIF(current_setting('app.current_org', true), '')::int);
        """)


def downgrade() -> None:
    for table in ("otp_challenges", "messages", "conversations", "contact_identities", "contacts"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON taskomni.{table};")
        op.execute(f"ALTER TABLE taskomni.{table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE taskomni.{table} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("otp_challenges", schema="taskomni")
    op.drop_table("messages", schema="taskomni")
    op.drop_table("conversations", schema="taskomni")
    op.drop_table("contact_identities", schema="taskomni")
    op.drop_table("contacts", schema="taskomni")

    op.drop_column("bots", "require_otp_for_linking")
    op.drop_column("bots", "resume_window_days")
    op.drop_column("bots", "memory_enabled")
