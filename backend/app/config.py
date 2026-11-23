"""Application settings, loaded from environment variables (prefix ``DEVOPS_``) or a ``.env`` file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # .env is read from the working directory, or the repo root when started from backend/.
    model_config = SettingsConfigDict(env_prefix="DEVOPS_", env_file=("../.env", ".env"), extra="ignore")

    # --- Core -------------------------------------------------------------------------------
    app_name: str = "DevOps AI Assistant"
    environment: str = "development"
    data_dir: Path = Path("./data")
    database_url: str | None = None  # defaults to sqlite in data_dir
    log_level: str = "INFO"
    log_json: bool = True
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    static_dir: Path | None = None  # built frontend to serve (set in Docker image)

    # --- Security ---------------------------------------------------------------------------
    # Fernet key used to encrypt stored integration credentials. If unset, one is generated and
    # written to <data_dir>/secret.key on first start (fine for local use; set it explicitly in prod).
    encryption_key: str | None = None
    # Secret used to sign session JWTs. Generated + persisted like the encryption key if unset.
    jwt_secret: str | None = None
    jwt_ttl_minutes: int = 480
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str | None = None  # if unset a random one is generated and logged once

    # --- Safety -----------------------------------------------------------------------------
    # Master switch for state-changing actions (trigger Jenkins build, ArgoCD sync). Even when true,
    # every action needs an explicit approval by an operator/admin in the UI.
    allow_write_actions: bool = False

    # --- LLM defaults (overridable in the UI under Integrations -> AI Model) ------------------
    llm_provider: str = "anthropic"
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "high"
    llm_max_tokens: int = 32000
    llm_max_tool_iterations: int = 25
    anthropic_api_key: str | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")

    # --- Integration HTTP behaviour -------------------------------------------------------------
    http_timeout_seconds: float = 30.0
    # PEM file with extra trusted CAs (e.g. corporate root CA). Default: the OS trust store.
    ca_bundle: Path | None = None
    tool_result_max_chars: int = 60_000

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'devops_agent.db').as_posix()}"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
