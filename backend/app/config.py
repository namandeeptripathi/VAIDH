"""Application configuration loaded from environment variables."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_VAIDH_HOME = Path.home() / ".vaidh"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VAIDH_",
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "test", "production"] = "development"
    database_url: str = f"sqlite:///{BACKEND_DIR / 'vaidh.db'}"
    frontend_origin: str = "http://localhost:3000"

    session_cookie_name: str = "vaidh_session"
    session_ttl_hours: int = 24
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    demo_password: str = "vaidh-local-demo-pass"
    seed_data_path: str = str(REPO_ROOT / "sample_data" / "seed_data.json")
    invitation_ttl_hours: int = 48

    # Encrypted private file storage (keys live OUTSIDE the repository).
    storage_root: str = str(DEFAULT_VAIDH_HOME / "storage")
    storage_key_file: str = str(DEFAULT_VAIDH_HOME / "vaidh_storage.key")
    storage_key_b64: str | None = None
    storage_key_id: str = "local-dev-key-1"
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MiB


def get_settings() -> Settings:
    return Settings()
