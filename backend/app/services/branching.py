"""Branch lifecycle helpers: default `main` branch, history traversal, and stale-review invalidation."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import uuid

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.models.branching import DocumentBranch, ReviewRequest
from app.models.editor import DocumentRevision, EditableDocument


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_default_branch(db: Session, editable_doc: EditableDocument) -> DocumentBranch | None:
    """Return the document's default (`main`) branch, creating it lazily if absent."""
    branch = db.scalar(
        select(DocumentBranch).where(
            DocumentBranch.editable_document_id == editable_doc.id,
            DocumentBranch.is_default.is_(True),
        )
    )
    if branch is not None:
        return branch

    if not editable_doc.current_revision_id:
        return None

    first_rev = db.scalar(
        select(DocumentRevision)
        .where(DocumentRevision.editable_document_id == editable_doc.id)
        .order_by(DocumentRevision.revision_number.asc())
        .limit(1)
    )
    if first_rev is None:
        return None

    now = utcnow()
    branch = DocumentBranch(
        id=str(uuid.uuid4()),
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        name="main",
        name_normalized="main",
        is_default=True,
        base_revision_id=first_rev.id,
        head_revision_id=editable_doc.current_revision_id,
        head_revision_number=editable_doc.current_revision_number or first_rev.revision_number,
        status="active",
        created_by=editable_doc.created_by,
        created_at=editable_doc.created_at or now,
        updated_at=now,
    )
    db.add(branch)
    db.flush()
    return branch


def get_branch_history(
    db: Session,
    editable_document_id: str,
    head_revision_id: str,
) -> list[DocumentRevision]:
    """Return all revisions reachable from `head_revision_id` ordered newest-first."""
    all_revs = db.scalars(
        select(DocumentRevision).where(
            DocumentRevision.editable_document_id == editable_document_id
        )
    ).all()
    by_id = {r.id: r for r in all_revs}
    if head_revision_id not in by_id:
        return []

    visited: set[str] = set()
    queue: deque[str] = deque([head_revision_id])
    while queue:
        rid = queue.popleft()
        if rid in visited:
            continue
        visited.add(rid)
        rev = by_id.get(rid)
        if not rev:
            continue
        if rev.parent_revision_id and rev.parent_revision_id in by_id:
            queue.append(rev.parent_revision_id)
        if rev.second_parent_revision_id and rev.second_parent_revision_id in by_id:
            queue.append(rev.second_parent_revision_id)

    result = [by_id[rid] for rid in visited]
    result.sort(key=lambda r: (r.revision_number, r.created_at), reverse=True)
    return result


def supersede_approved_reviews_for_branch(
    db: Session,
    source_branch_id: str,
    new_revision_id: str,
) -> None:
    """Ensure prior approvals never silently carry over when a source or target branch advances."""
    now = utcnow()
    db.execute(
        update(ReviewRequest)
        .where(
            ReviewRequest.status == "approved",
            or_(
                and_(
                    ReviewRequest.source_branch_id == source_branch_id,
                    ReviewRequest.source_revision_id != new_revision_id,
                ),
                and_(
                    ReviewRequest.target_branch_id == source_branch_id,
                    ReviewRequest.target_revision_id != new_revision_id,
                ),
            ),
        )
        .values(status="superseded", updated_at=now)
        .execution_options(synchronize_session=False)
    )
