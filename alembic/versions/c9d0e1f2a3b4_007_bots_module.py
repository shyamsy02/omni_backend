"""007_bots_module

Revision ID: c9d0e1f2a3b4
Revises: b8c9d1e2f3a4
Create Date: 2026-12-18 11:52:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b8c9d1e2f3a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=32), server_default="native", nullable=False),
        sa.Column("domain", sa.String(length=64), server_default="general", nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=True),
        sa.Column("greeting", sa.Text(), nullable=True),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("handoff_keywords", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("llm_provider", sa.String(length=32), server_default="deepseek", nullable=False),
        sa.Column("llm_model", sa.String(length=80), server_default="deepseek-chat", nullable=False),
        sa.Column("temperature", sa.Float(), server_default="0.3", nullable=False),
        sa.Column("llm_credentials_enc", sa.Text(), nullable=True),
        sa.Column("daily_token_limit", sa.Integer(), server_default="200000", nullable=False),
        sa.Column("secret_prefix", sa.String(length=24), nullable=True),
        sa.Column("secret_hash", sa.String(length=64), nullable=True),
        sa.Column("prev_secret_hash", sa.String(length=64), nullable=True),
        sa.Column("prev_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tool_ids", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["members.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bots_org_id", "bots", ["org_id"], unique=False)
    op.create_index(
        "uq_bots_secret_hash",
        "bots",
        ["secret_hash"],
        unique=True,
        postgresql_where=sa.text("secret_hash IS NOT NULL"),
    )

    op.execute("ALTER TABLE bots ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE bots FORCE ROW LEVEL SECURITY;")
    op.execute("""
        CREATE POLICY tenant_isolation ON bots
        USING (org_id = NULLIF(current_setting('app.current_org', true), '')::int);
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON bots;")
    op.execute("ALTER TABLE bots NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE bots DISABLE ROW LEVEL SECURITY;")
    op.drop_index("uq_bots_secret_hash", table_name="bots")
    op.drop_index("ix_bots_org_id", table_name="bots")
    op.drop_table("bots")
