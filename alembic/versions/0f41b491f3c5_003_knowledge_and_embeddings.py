"""003_knowledge_and_embeddings

Revision ID: 0f41b491f3c5
Revises: d1da8d460810
Create Date: 2026-11-17 18:28:49.012236

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0f41b491f3c5'
down_revision: Union[str, Sequence[str], None] = 'd1da8d460810'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. Embeddings
    op.create_table('embeddings',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('entity_type', sa.String(length=50), nullable=False),
        sa.Column('entity_id', sa.Integer(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('embedding_data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_embeddings_org_id_organizations'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_embeddings')),
        sa.UniqueConstraint('org_id', 'entity_type', 'entity_id', name='uq_embeddings_entity')
    )
    op.create_index(op.f('ix_embeddings_org_id'), 'embeddings', ['org_id'], unique=False)

    # 2. KB Collections
    op.create_table('kb_collections',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('public_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('slug', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_kb_collections_org_id_organizations'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kb_collections')),
        sa.UniqueConstraint('org_id', 'slug', name='uq_kb_collections_org_slug')
    )
    op.create_index(op.f('ix_kb_collections_org_id'), 'kb_collections', ['org_id'], unique=False)
    op.create_index(op.f('ix_kb_collections_public_id'), 'kb_collections', ['public_id'], unique=True)

    # 3. KB Articles
    op.create_table('kb_articles',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('public_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('collection_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('slug', sa.String(length=255), nullable=False),
        sa.Column('body_markdown', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('search_vector', postgresql.TSVECTOR(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['collection_id'], ['kb_collections.id'], name=op.f('fk_kb_articles_collection_id_kb_collections'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_kb_articles_org_id_organizations'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kb_articles')),
        sa.UniqueConstraint('org_id', 'slug', name='uq_kb_articles_org_slug')
    )
    op.create_index(op.f('ix_kb_articles_collection_id'), 'kb_articles', ['collection_id'], unique=False)
    op.create_index(op.f('ix_kb_articles_org_id'), 'kb_articles', ['org_id'], unique=False)
    op.create_index(op.f('ix_kb_articles_public_id'), 'kb_articles', ['public_id'], unique=True)
    op.create_index('ix_kb_articles_search_vector', 'kb_articles', ['search_vector'], unique=False, postgresql_using='gin')

    # 4. Row-Level Security for new tenant tables
    for table in ('embeddings', 'kb_collections', 'kb_articles'):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (org_id = NULLIF(current_setting('app.current_org', true), '')::int);
        """)


def downgrade() -> None:
    """Downgrade schema."""
    for table in ('kb_articles', 'kb_collections', 'embeddings'):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table};")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;")

    op.drop_index('ix_kb_articles_search_vector', table_name='kb_articles', postgresql_using='gin')
    op.drop_index(op.f('ix_kb_articles_public_id'), table_name='kb_articles')
    op.drop_index(op.f('ix_kb_articles_org_id'), table_name='kb_articles')
    op.drop_index(op.f('ix_kb_articles_collection_id'), table_name='kb_articles')
    op.drop_table('kb_articles')
    op.drop_index(op.f('ix_kb_collections_public_id'), table_name='kb_collections')
    op.drop_index(op.f('ix_kb_collections_org_id'), table_name='kb_collections')
    op.drop_table('kb_collections')
    op.drop_index(op.f('ix_embeddings_org_id'), table_name='embeddings')
    op.drop_table('embeddings')
