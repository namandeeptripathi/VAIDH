"""Cross-site safe CSRF protection for cookie-authenticated endpoints.

Why HMAC-derived session-bound tokens instead of client-readable cookies:
- In production the frontend (e.g. https://vaidh-kappa.vercel.app) and backend
  (e.g. https://vaidh.onrender.com) are different sites, so frontend JavaScript
  cannot read cookies set on the backend origin.
- Deriving the CSRF token via HMAC-SHA256 using the DB-only `session.token_hash`
  keeps the secret strictly server-side, binds the token to the active session,
  rotates it automatically on login/registration, invalidates it on logout, and
  requires zero extra database columns or cross-site cookie reads.
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlsplit

CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_CONTEXT_LABEL = b"vaidh-csrf-v1"
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def derive_csrf_token(session_token_hash: str) -> str:
    """Derive a deterministic, unforgeable CSRF token bound to a session hash."""
    return hmac.new(
        session_token_hash.encode("utf-8"),
        CSRF_CONTEXT_LABEL,
        hashlib.sha256,
    ).hexdigest()


def verify_csrf_token(expected_token: str, provided_token: str | None) -> bool:
    """Constant-time verification of a client-supplied CSRF token."""
    if not provided_token or not expected_token:
        return False
    return hmac.compare_digest(expected_token, provided_token.strip())


def extract_origin(url_value: str) -> str | None:
    """Extract normalized `scheme://netloc` origin from an Origin or Referer header."""
    raw = (url_value or "").strip()
    if not raw or raw.lower() == "null":
        return None
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def origin_matches(candidate_origin_or_url: str, expected_origin: str) -> bool:
    """Return True iff the candidate URL/Origin exactly matches the trusted origin."""
    candidate = extract_origin(candidate_origin_or_url)
    expected = extract_origin(expected_origin)
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate, expected)
