import datetime
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, TimestampMixin


class Bot(Base, TimestampMixin):
    __tablename__ = "bots"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="native", nullable=False)
    domain: Mapped[str] = mapped_column(String(64), default="general", nullable=False)
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    greeting: Mapped[str | None] = mapped_column(Text, nullable=True)
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    handoff_keywords: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # LLM configuration
    llm_provider: Mapped[str] = mapped_column(String(32), default="deepseek", nullable=False)
    llm_model: Mapped[str] = mapped_column(String(80), default="deepseek-chat", nullable=False)
    temperature: Mapped[float] = mapped_column(Float, default=0.3, nullable=False)
    llm_credentials_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    daily_token_limit: Mapped[int] = mapped_column(Integer, default=200000, nullable=False)

    # Alphanumeric secret key (tbk_<32 alphanumeric>)
    secret_prefix: Mapped[str | None] = mapped_column(String(24), nullable=True)
    secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    prev_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prev_expires_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Continuity & memory settings
    memory_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    resume_window_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7", nullable=False)
    require_otp_for_linking: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)

    # Linked tools
    tool_ids: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
