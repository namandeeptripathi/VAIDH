"""Secure random token generation and SHA-256 hashing."""

import hashlib
import secrets


def generate_token(num_bytes: int = 32) -> str:
    """Return a URL-safe CSPRNG token (default 256 bits of entropy)."""
    return secrets.token_urlsafe(num_bytes)


def hash_token(token: str) -> str:
    """Return hex SHA-256 digest of a raw session or invitation token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
