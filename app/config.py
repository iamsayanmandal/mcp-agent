"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings for Twiggy Genie."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    port: int = 8000
    public_base_url: str = "http://localhost:8000"
    auth_secret: str = "dev-secret-change-in-production-32bytes"

    # LLM settings (OpenAI-compatible: Groq or OpenRouter)
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "openai/gpt-oss-120b"

    # Storage: "firestore" or "memory"
    storage_backend: str = "memory"

    # Firebase Admin
    firebase_service_account_path: str = ""
    firebase_service_account_json: str = ""

    # Firebase Web Config (served to frontend)
    firebase_web_api_key: str = ""
    firebase_web_auth_domain: str = ""
    firebase_web_project_id: str = ""
    firebase_web_app_id: str = ""

    # Constants from proposal
    confirmation_ttl_seconds: int = 300
    high_value_threshold: int = 2000
    default_eval_budget: int = 500
    travel_speed_kmh: float = 25.0

    @property
    def data_dir(self) -> Path:
        return BASE_DIR / "data"


@lru_cache
def get_settings() -> Settings:
    return Settings()
