from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DEBUG: bool = False
    POSTGRES_USER: str = "vocal_user"
    POSTGRES_PASSWORD: str
    POSTGRES_HOST: str = "127.0.0.1"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "omni_task"

    REDIS_BROKER_URL: str = "redis://127.0.0.1:6379/0"
    REDIS_CACHE_URL: str = "redis://127.0.0.1:6379/1"
    REDIS_LIMIT_URL: str = "redis://127.0.0.1:6379/2"

    SECRET_KEY: str
    API_KEY_PEPPER: str
    DEEPSEEK_API_KEY_1: str | None = None
    OPENAI_API_KEY: str | None = None
    ANTHROPIC_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None

    @computed_field
    @property
    def DATABASE_ASYNC_URL(self) -> str:
        return (f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}")

    @computed_field
    @property
    def DATABASE_SYNC_URL(self) -> str:  # Celery tasks and Alembic
        return self.DATABASE_ASYNC_URL.replace("+asyncpg", "+psycopg")

settings = Settings()
