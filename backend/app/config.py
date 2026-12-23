"""Application configuration loaded from environment variables."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.passwords import validate_password_strength

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_VAIDH_HOME = Path.home() / ".vaidh"

DEFAULT_DEMO_PASSWORD = "vaidh-local-demo-pass"
DEFAULT_STORAGE_KEY_ID = "local-dev-key-1"
AES_KEY_BYTES = 32


class ProductionConfigurationError(ValueError):
    """Raised when VAIDH_ENV=production is started with unsafe or incomplete configuration."""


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

    # Rate-limiting defaults (in-memory single-process sliding window; see docs).
    login_rate_limit_attempts: int = 5
    login_rate_limit_window_seconds: int = 300
    register_rate_limit_attempts: int = 10
    register_rate_limit_window_seconds: int = 900
    workspace_create_rate_limit_attempts: int = 10
    workspace_create_rate_limit_window_seconds: int = 300
    client_create_rate_limit_attempts: int = 20
    client_create_rate_limit_window_seconds: int = 300
    matter_create_rate_limit_attempts: int = 20
    matter_create_rate_limit_window_seconds: int = 300
    invitation_create_rate_limit_attempts: int = 20
    invitation_create_rate_limit_window_seconds: int = 300
    invitation_accept_rate_limit_attempts: int = 10
    invitation_accept_rate_limit_window_seconds: int = 300
    password_reset_rate_limit_attempts: int = 5
    password_reset_rate_limit_window_seconds: int = 900
    password_reset_ttl_minutes: int = 30

    # Observability settings (Phase 7E.5).
    log_level: str = "INFO"
    metrics_token: str | None = None

    demo_mode_enabled: bool = False
    demo_password: str | None = DEFAULT_DEMO_PASSWORD
    seed_data_path: str = str(REPO_ROOT / "sample_data" / "seed_data.json")
    invitation_ttl_hours: int = 48

    # Encrypted storage backend:
    # - "filesystem": local development/test encrypted `.enc` files under VAIDH_STORAGE_ROOT.
    # - "database": durable AES-256-GCM ciphertext stored in PostgreSQL BYTEA (`document_blobs`).
    # Production strictly requires "database" to avoid ephemeral filesystem data loss.
    storage_backend: Literal["filesystem", "database"] = "filesystem"
    # Encrypted private file storage (keys live OUTSIDE the repository).
    storage_root: str = str(DEFAULT_VAIDH_HOME / "storage")
    storage_key_file: str = str(DEFAULT_VAIDH_HOME / "vaidh_storage.key")
    storage_key_b64: str | None = None
    storage_key_id: str = DEFAULT_STORAGE_KEY_ID
    # Optional JSON object mapping historical key_id -> base64-encoded 32-byte AES-256 key.
    storage_previous_keys_json: str | None = None
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MiB


def validate_production_settings(settings: Settings) -> None:
    """Validate mandatory security requirements when VAIDH_ENV=production.

    Raises `ProductionConfigurationError` listing every violation without
    ever echoing secret values (passwords, keys, or database credentials).
    """
    if settings.env != "production":
        return

    errors: list[str] = []

    if not settings.session_cookie_secure:
        errors.append(
            "VAIDH_SESSION_COOKIE_SECURE must be true when VAIDH_ENV=production."
        )

    if not settings.session_cookie_name or not settings.session_cookie_name.strip():
        errors.append("VAIDH_SESSION_COOKIE_NAME must be set and non-empty in production.")

    if settings.session_ttl_hours <= 0:
        errors.append("VAIDH_SESSION_TTL_HOURS must be a positive integer in production.")

    frontend_origin = (settings.frontend_origin or "").strip()
    if not frontend_origin.lower().startswith("https://") or "*" in frontend_origin:
        errors.append(
            "VAIDH_FRONTEND_ORIGIN must be an explicit https:// origin (no wildcards) "
            "when VAIDH_ENV=production."
        )

    db_url = (settings.database_url or "").strip()
    if not db_url:
        errors.append("VAIDH_DATABASE_URL must be explicitly configured in production.")
    elif db_url.lower().startswith("sqlite"):
        errors.append(
            "SQLite is not allowed when VAIDH_ENV=production. Configure VAIDH_DATABASE_URL "
            "with a production database (e.g. PostgreSQL)."
        )

    demo_pw_explicitly_set = "demo_password" in settings.model_fields_set
    demo_pw = (settings.demo_password or "").strip()
    if settings.demo_mode_enabled:
        if not demo_pw_explicitly_set or not demo_pw:
            errors.append(
                "VAIDH_DEMO_PASSWORD must be explicitly configured when VAIDH_DEMO_MODE_ENABLED=true "
                "in production."
            )
        elif demo_pw == DEFAULT_DEMO_PASSWORD:
            errors.append(
                "VAIDH_DEMO_PASSWORD must not use the insecure local default password when "
                "VAIDH_DEMO_MODE_ENABLED=true in production."
            )
        else:
            pw_error = validate_password_strength(demo_pw)
            if pw_error is not None:
                errors.append(
                    f"VAIDH_DEMO_PASSWORD does not meet production strength requirements: {pw_error}"
                )
    elif demo_pw_explicitly_set and demo_pw:
        errors.append(
            "VAIDH_DEMO_PASSWORD must not be set when VAIDH_ENV=production "
            "(demo credentials and demo authentication are disabled in production)."
        )

    if settings.storage_backend != "database":
        errors.append(
            "VAIDH_STORAGE_BACKEND must be 'database' when VAIDH_ENV=production "
            "(ephemeral filesystem storage is disabled in production)."
        )

    key_b64 = (settings.storage_key_b64 or "").strip()
    if not key_b64:
        errors.append(
            "VAIDH_STORAGE_KEY_B64 must be explicitly configured in production; "
            "local key-file fallback is disabled when VAIDH_ENV=production."
        )
    else:
        try:
            decoded_key = base64.b64decode(key_b64, validate=True)
        except Exception:
            errors.append("VAIDH_STORAGE_KEY_B64 is not valid base64.")
        else:
            if len(decoded_key) != AES_KEY_BYTES:
                errors.append(
                    "VAIDH_STORAGE_KEY_B64 must decode to exactly 32 bytes for AES-256-GCM."
                )

    key_id = (settings.storage_key_id or "").strip()
    if not key_id or key_id == DEFAULT_STORAGE_KEY_ID:
        errors.append(
            "VAIDH_STORAGE_KEY_ID must be explicitly set to a non-default production "
            "key identifier when VAIDH_ENV=production."
        )

    prev_keys_raw = (settings.storage_previous_keys_json or "").strip()
    if prev_keys_raw:
        try:
            prev_map = json.loads(prev_keys_raw)
        except Exception:
            errors.append("VAIDH_STORAGE_PREVIOUS_KEYS_JSON is not valid JSON.")
        else:
            if not isinstance(prev_map, dict):
                errors.append(
                    "VAIDH_STORAGE_PREVIOUS_KEYS_JSON must be a JSON object mapping key_id to base64 key."
                )
            else:
                for prev_id, prev_b64 in prev_map.items():
                    if not isinstance(prev_id, str) or not prev_id.strip():
                        errors.append(
                            "VAIDH_STORAGE_PREVIOUS_KEYS_JSON contains an invalid empty key identifier."
                        )
                        continue
                    if prev_id.strip() == key_id:
                        errors.append(
                            "VAIDH_STORAGE_PREVIOUS_KEYS_JSON must not duplicate VAIDH_STORAGE_KEY_ID."
                        )
                        continue
                    if not isinstance(prev_b64, str) or not prev_b64.strip():
                        errors.append(
                            f"Historical key entry '{prev_id.strip()}' in VAIDH_STORAGE_PREVIOUS_KEYS_JSON is empty."
                        )
                        continue
                    try:
                        decoded_prev = base64.b64decode(prev_b64.strip(), validate=True)
                    except Exception:
                        errors.append(
                            f"Historical key entry '{prev_id.strip()}' is not valid base64."
                        )
                    else:
                        if len(decoded_prev) != AES_KEY_BYTES:
                            errors.append(
                                f"Historical key entry '{prev_id.strip()}' must decode to exactly 32 bytes."
                            )

    if errors:
        bullet_list = "\n".join(f"  - {msg}" for msg in errors)
        raise ProductionConfigurationError(
            "Refusing to start with unsafe production configuration (VAIDH_ENV=production):\n"
            f"{bullet_list}"
        )


def get_settings() -> Settings:
    return Settings()
