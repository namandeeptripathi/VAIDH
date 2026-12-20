"""Workspace domain helpers for folders, documents, and safe case-scoped search."""

from __future__ import annotations

from pathlib import PurePosixPath
import re

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.document import Document, Folder


def normalize_folder_name(raw_name: str) -> str:
    name = (raw_name or "").strip()
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid folder name.",
        )
    if len(name) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder name is too long.",
        )
    return name


def require_folder_in_matter(db: Session, folder_id: str, matter_id: str) -> Folder:
    folder = db.get(Folder, folder_id)
    if not folder or folder.matter_id != matter_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found.",
        )
    return folder


def ensure_no_folder_cycle(db: Session, folder_id: str, new_parent_id: str | None) -> None:
    """Prevent moving a folder into itself or any of its descendants."""
    current = new_parent_id
    visited: set[str] = set()
    while current is not None:
        if current == folder_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot move a folder into itself or one of its subfolders.",
            )
        if current in visited:
            break
        visited.add(current)
        parent = db.get(Folder, current)
        current = parent.parent_id if parent else None


def resolve_collision_safe_display_name(
    db: Session,
    *,
    matter_id: str,
    folder_id: str | None,
    desired_name: str,
) -> str:
    """Avoid silently overwriting an existing document when filenames collide."""
    stmt = select(Document.display_name).where(
        Document.matter_id == matter_id,
        Document.folder_id == folder_id,
    )
    existing = {row for row in db.scalars(stmt).all()}
    if desired_name not in existing:
        return desired_name

    path = PurePosixPath(desired_name)
    stem = path.stem
    suffix = path.suffix
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){suffix}"
        if candidate not in existing:
            return candidate
        counter += 1


def build_breadcrumbs(db: Session, folder: Folder | None) -> list[dict[str, str]]:
    trail: list[dict[str, str]] = []
    current = folder
    visited: set[str] = set()
    while current is not None and current.id not in visited:
        visited.add(current.id)
        trail.append({"id": current.id, "name": current.name})
        current = db.get(Folder, current.parent_id) if current.parent_id else None
    trail.reverse()
    return trail


def build_safe_snippet(text: str, query: str, radius: int = 80) -> str | None:
    if not text or not query:
        return None
    match = re.search(re.escape(query), text, flags=re.IGNORECASE)
    if not match:
        return None
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    snippet = text[start:end].replace("\n", " ").strip()
    if start > 0:
        snippet = f"...{snippet}"
    if end < len(text):
        snippet = f"{snippet}..."
    return snippet
