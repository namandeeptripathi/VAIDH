"""Argon2id password hashing and password strength validation helpers."""

import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_hasher = PasswordHasher()

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 255
_LETTER_RE = re.compile(r"[A-Za-z]")
_DIGIT_RE = re.compile(r"[0-9]")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def validate_password_strength(password: str, *, email: str | None = None) -> str | None:
    """Return a user-friendly error message if the password is weak, else None."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
    if len(password) > PASSWORD_MAX_LENGTH:
        return f"Password must be at most {PASSWORD_MAX_LENGTH} characters long."
    if not password.strip():
        return "Password cannot be blank or whitespace only."
    if not _LETTER_RE.search(password):
        return "Password must include at least one letter."
    if not _DIGIT_RE.search(password):
        return "Password must include at least one number."
    if email and password.strip().lower() == email.strip().lower():
        return "Password cannot be the same as your email address."
    return None
