"""ORM models implemented across Milestones 1 through 6."""

from app.models.ai import (
    AIAttempt,
    AICaseInstruction,
    AIFeedback,
    AIRequest,
    AISuggestion,
)
from app.models.audit import AuditEvent
from app.models.branching import (
    DocumentBranch,
    MergeRecord,
    ReviewApproval,
    ReviewComment,
    ReviewRequest,
)
from app.models.document import Document, Folder
from app.models.editor import DocumentComment, DocumentReference, DocumentRevision, EditableDocument
from app.models.identity import Firm, FirmMembership, Invitation, User, UserSession
from app.models.matter import Client, Matter, MatterMembership

__all__ = [
    "AIAttempt",
    "AICaseInstruction",
    "AIFeedback",
    "AIRequest",
    "AISuggestion",
    "AuditEvent",
    "Client",
    "Document",
    "DocumentBranch",
    "DocumentComment",
    "DocumentReference",
    "DocumentRevision",
    "EditableDocument",
    "Firm",
    "FirmMembership",
    "Folder",
    "Invitation",
    "Matter",
    "MatterMembership",
    "MergeRecord",
    "ReviewApproval",
    "ReviewComment",
    "ReviewRequest",
    "User",
    "UserSession",
]
