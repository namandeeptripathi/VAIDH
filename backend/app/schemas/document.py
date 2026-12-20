"""Pydantic schemas for folders, documents, search, and safe preview."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class BreadcrumbItem(BaseModel):
    id: str
    name: str


class FolderItem(BaseModel):
    id: str
    matter_id: str
    parent_id: str | None
    name: str
    created_at: datetime
    updated_at: datetime


class FolderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_id: str | None = None


class FolderRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class FolderMoveRequest(BaseModel):
    target_parent_id: str | None = None


class DocumentItem(BaseModel):
    id: str
    matter_id: str
    folder_id: str | None
    original_filename: str
    display_name: str
    detected_file_type: str
    detected_mime_type: str
    size_bytes: int
    sha256_checksum: str
    status: str  # active | staged_replacement | archived
    source_id: str | None
    source_revision: int | None
    replaces_source_revision: int | None
    extraction_status: str
    encryption_algorithm: str
    created_at: datetime
    updated_at: datetime


class DocumentRenameRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)


class DocumentMoveRequest(BaseModel):
    target_folder_id: str | None = None


class WorkspaceListingResponse(BaseModel):
    matter_id: str
    current_folder_id: str | None
    breadcrumbs: list[BreadcrumbItem]
    folders: list[FolderItem]
    documents: list[DocumentItem]
    all_folders: list[FolderItem]


class SearchResultItem(BaseModel):
    document_id: str
    matter_id: str
    matter_name: str
    folder_id: str | None
    display_name: str
    detected_file_type: str
    status: str
    source_id: str | None
    source_revision: int | None
    extraction_status: str
    match_in: str  # filename | content | both
    snippet: str | None


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResultItem]
    unindexed_count: int
    truncated: bool = False


class DocxPreviewResponse(BaseModel):
    document_id: str
    display_name: str
    detected_file_type: str
    blocks: list[dict[str, Any]]
