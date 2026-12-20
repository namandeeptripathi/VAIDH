"""Prompt template loader with explicit version metadata."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

PROMPTS_DIR = Path(__file__).resolve().parent
_VERSION_RE = re.compile(r"^<!--\s*version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*-->\s*$", re.MULTILINE)


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: str
    sha256: str
    content: str


def load_prompt(filename: str) -> PromptTemplate:
    """Load a versioned prompt template from the prompts directory."""
    path = (PROMPTS_DIR / filename).resolve()
    if path.parent != PROMPTS_DIR:
        raise ValueError("Invalid prompt filename")
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template not found: {filename}")

    raw = path.read_text(encoding="utf-8")
    match = _VERSION_RE.search(raw)
    if not match:
        raise ValueError(f"Prompt template {filename} is missing a version header")

    version = match.group(1)
    body = _VERSION_RE.sub("", raw, count=1).strip()
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return PromptTemplate(name=filename, version=version, sha256=digest, content=body)
