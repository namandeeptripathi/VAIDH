"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import { getSearchTruncationMessage } from "@/lib/format";
import type {
  DocumentItem,
  FolderItem,
  SearchResponse,
  WorkspaceListingResponse,
} from "@/lib/types";
import { DocumentPreviewModal } from "./DocumentPreviewModal";

interface DocumentWorkspaceProps {
  matterId: string;
  canModify: boolean;
  canEdit?: boolean;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function DocumentWorkspace({
  matterId,
  canModify,
  canEdit = false,
}: DocumentWorkspaceProps) {
  const router = useRouter();
  const [currentFolderId, setCurrentFolderId] = useState<string | null>(null);
  const [workspace, setWorkspace] = useState<WorkspaceListingResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [creatingEditableId, setCreatingEditableId] = useState<string | null>(null);

  const [newFolderName, setNewFolderName] = useState("");
  const [uploading, setUploading] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResult, setSearchResult] = useState<SearchResponse | null>(null);
  const [searching, setSearching] = useState(false);

  const [previewTarget, setPreviewTarget] = useState<{
    id: string;
    display_name: string;
    detected_file_type: string;
  } | null>(null);

  const loadWorkspace = useCallback(
    async (folderId: string | null) => {
      setLoading(true);
      setError(null);
      try {
        const data = await api.listWorkspace(matterId, folderId);
        setWorkspace(data);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Failed to load workspace.");
      } finally {
        setLoading(false);
      }
    },
    [matterId],
  );

  useEffect(() => {
    loadWorkspace(currentFolderId);
  }, [currentFolderId, loadWorkspace]);

  async function handleCreateFolder(e: FormEvent) {
    e.preventDefault();
    if (!newFolderName.trim()) return;
    setActionError(null);
    setActionMessage(null);
    try {
      await api.createFolder(matterId, newFolderName.trim(), currentFolderId);
      setNewFolderName("");
      setActionMessage("Folder created.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to create folder.");
    }
  }

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setActionError(null);
    setActionMessage(null);
    setUploading(true);
    try {
      const uploaded = await api.uploadDocument(matterId, file, currentFolderId);
      setActionMessage(`Uploaded "${uploaded.display_name}" (encrypted at rest).`);
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Upload failed.");
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleRenameFolder(folder: FolderItem) {
    const next = window.prompt("Rename folder:", folder.name);
    if (!next || next.trim() === folder.name) return;
    setActionError(null);
    setActionMessage(null);
    try {
      await api.renameFolder(folder.id, next.trim());
      setActionMessage("Folder renamed.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to rename folder.");
    }
  }

  async function handleDeleteFolder(folder: FolderItem) {
    if (!window.confirm(`Delete empty folder "${folder.name}"?`)) return;
    setActionError(null);
    setActionMessage(null);
    try {
      await api.deleteFolder(folder.id);
      setActionMessage("Folder deleted.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to delete folder.");
    }
  }

  async function handleRenameDocument(doc: DocumentItem) {
    const next = window.prompt("Rename document:", doc.display_name);
    if (!next || next.trim() === doc.display_name) return;
    setActionError(null);
    setActionMessage(null);
    try {
      await api.renameDocument(doc.id, next.trim());
      setActionMessage("Document renamed.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to rename document.");
    }
  }

  async function handleMoveDocument(doc: DocumentItem, targetFolderId: string) {
    setActionError(null);
    setActionMessage(null);
    try {
      await api.moveDocument(doc.id, targetFolderId === "__root__" ? null : targetFolderId);
      setActionMessage("Document moved.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to move document.");
    }
  }

  async function handleMoveFolder(folder: FolderItem, targetParentId: string) {
    setActionError(null);
    setActionMessage(null);
    try {
      await api.moveFolder(folder.id, targetParentId === "__root__" ? null : targetParentId);
      setActionMessage("Folder moved.");
      await loadWorkspace(currentFolderId);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Unable to move folder.");
    }
  }

  async function handleCreateEditableCopy(doc: DocumentItem) {
    setCreatingEditableId(doc.id);
    setActionError(null);
    setActionMessage(null);
    try {
      const created = await api.createEditableFromSource(doc.id);
      router.push(
        `/matters/${encodeURIComponent(matterId)}/editor/${encodeURIComponent(created.id)}`,
      );
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Unable to create editable copy.",
      );
    } finally {
      setCreatingEditableId(null);
    }
  }

  async function handleSearch(e: FormEvent) {
    e.preventDefault();
    const q = searchQuery.trim();
    if (!q) {
      setSearchResult(null);
      return;
    }
    setSearching(true);
    setActionError(null);
    try {
      const res = await api.searchMatter(matterId, q);
      setSearchResult(res);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Search failed.");
    } finally {
      setSearching(false);
    }
  }

  return (
    <section className="panel ws-panel" aria-labelledby="documents-folders-heading">
      <div className="ws-panel-header">
        <div>
          <h2 id="documents-folders-heading" className="ws-panel-title">
            Documents &amp; Folders
          </h2>
          <p className="ws-panel-subtitle">
            Encrypted at rest (AES-256-GCM). Access is rechecked on every request.
          </p>
        </div>

        <form onSubmit={handleSearch} className="ws-search-form" role="search">
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search this matter..."
            aria-label="Search this matter"
            className="ws-input"
          />
          <button type="submit" className="btn btn-secondary btn-sm" disabled={searching}>
            {searching ? "Searching..." : "Search"}
          </button>
          {searchResult && (
            <button
              type="button"
              className="btn btn-subtle btn-sm"
              onClick={() => {
                setSearchQuery("");
                setSearchResult(null);
              }}
            >
              Clear
            </button>
          )}
        </form>
      </div>

      {actionError && (
        <div className="alert-error ws-alert" role="alert">
          {actionError}
        </div>
      )}
      {actionMessage && (
        <div className="alert-success ws-alert" role="status">
          {actionMessage}
        </div>
      )}

      {searchResult ? (
        <div className="ws-search-results">
          <h3 className="ws-search-title">
            Search results for &ldquo;{searchResult.query}&rdquo; ({searchResult.results.length})
          </h3>
          {searchResult.unindexed_count > 0 && (
            <p className="muted-sm ws-search-note">
              Note: {searchResult.unindexed_count} file(s) in this matter are not text-indexed.
            </p>
          )}
          {(() => {
            const truncationMessage = getSearchTruncationMessage(searchResult.truncated);
            return truncationMessage ? (
              <p className="muted-sm ws-search-note" role="status">
                {truncationMessage}
              </p>
            ) : null;
          })()}
          {searchResult.results.length === 0 ? (
            <div className="ws-empty">
              <p className="ws-empty-title">No matching documents</p>
              <p className="ws-empty-text">No authorized documents matched your search.</p>
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table ws-table">
                <thead>
                  <tr>
                    <th>Document</th>
                    <th>Match</th>
                    <th>Snippet</th>
                    <th className="ws-col-actions">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {searchResult.results.map((hit) => (
                    <tr key={hit.document_id}>
                      <td>
                        <span className="ws-cell-strong">{hit.display_name}</span>
                        <div className="muted-sm">
                          {hit.detected_file_type.toUpperCase()} &middot;{" "}
                          {hit.status === "staged_replacement" ? "Staged replacement" : hit.status}
                        </div>
                      </td>
                      <td>
                        <span className="badge">{hit.match_in}</span>
                      </td>
                      <td className="muted-sm">{hit.snippet ?? "Matched filename"}</td>
                      <td className="ws-col-actions">
                        <div className="row-actions ws-row-actions">
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() =>
                              setPreviewTarget({
                                id: hit.document_id,
                                display_name: hit.display_name,
                                detected_file_type: hit.detected_file_type,
                              })
                            }
                          >
                            Preview
                          </button>
                          <a
                            className="btn btn-secondary btn-sm"
                            href={api.downloadUrl(hit.document_id)}
                          >
                            Download
                          </a>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ) : (
        <>
          <div className="workspace-toolbar ws-toolbar">
            <nav className="breadcrumbs ws-breadcrumbs" aria-label="Folder breadcrumbs">
              <button
                type="button"
                className="breadcrumb-link"
                onClick={() => setCurrentFolderId(null)}
              >
                Root
              </button>
              {workspace?.breadcrumbs.map((crumb) => (
                <span key={crumb.id}>
                  <span className="ws-crumb-sep" aria-hidden="true">
                    /
                  </span>
                  <button
                    type="button"
                    className="breadcrumb-link"
                    onClick={() => setCurrentFolderId(crumb.id)}
                  >
                    {crumb.name}
                  </button>
                </span>
              ))}
            </nav>

            {canModify && (
              <div className="toolbar-actions ws-toolbar-actions">
                <form onSubmit={handleCreateFolder} className="inline-form">
                  <input
                    type="text"
                    value={newFolderName}
                    onChange={(e) => setNewFolderName(e.target.value)}
                    placeholder="New folder name"
                    aria-label="New folder name"
                    className="ws-input ws-input-sm"
                  />
                  <button type="submit" className="btn btn-secondary btn-sm">
                    Create folder
                  </button>
                </form>

                <label
                  className={`btn btn-primary btn-inline btn-sm ws-upload-label ${uploading ? "disabled" : ""}`}
                >
                  {uploading ? (
                    <>
                      <span className="spinner" aria-hidden="true" />
                      <span>Uploading...</span>
                    </>
                  ) : (
                    "Upload PDF / DOCX"
                  )}
                  <input
                    type="file"
                    accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    onChange={handleUpload}
                    disabled={uploading}
                    className="sr-only"
                  />
                </label>
              </div>
            )}
          </div>

          {loading ? (
            <div className="ws-loading" role="status" aria-live="polite">
              <span className="spinner" aria-hidden="true" />
              <span>Loading folders and documents...</span>
            </div>
          ) : error ? (
            <div className="alert-error ws-alert" role="alert">
              {error}
            </div>
          ) : workspace && workspace.folders.length === 0 && workspace.documents.length === 0 ? (
            <div className="ws-empty">
              <p className="ws-empty-title">This folder is empty</p>
              <p className="ws-empty-text">
                {canModify
                  ? "Upload a PDF or DOCX file or create a subfolder using the toolbar above."
                  : "No files or folders have been added to this location yet."}
              </p>
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table ws-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Type / Status</th>
                    <th>Size</th>
                    <th>Updated</th>
                    <th className="ws-col-actions">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {workspace?.folders.map((folder) => (
                    <tr key={folder.id}>
                      <td>
                        <button
                          type="button"
                          className="folder-link ws-folder-link"
                          onClick={() => setCurrentFolderId(folder.id)}
                        >
                          <svg
                            className="ws-folder-icon"
                            viewBox="0 0 16 16"
                            fill="none"
                            aria-hidden="true"
                          >
                            <path
                              d="M1.75 4.25A1.25 1.25 0 013 3h2.8l1.2 1.5H13A1.25 1.25 0 0114.25 5.75v6A1.25 1.25 0 0113 13H3a1.25 1.25 0 01-1.25-1.25v-7.5z"
                              stroke="currentColor"
                              strokeWidth="1.3"
                              strokeLinejoin="round"
                            />
                          </svg>
                          <span>{folder.name}</span>
                        </button>
                      </td>
                      <td>
                        <span className="badge">folder</span>
                      </td>
                      <td className="muted-sm">&mdash;</td>
                      <td className="muted-sm ws-nowrap">
                        {new Date(folder.updated_at).toLocaleDateString()}
                      </td>
                      <td className="ws-col-actions">
                        {canModify ? (
                          <div className="row-actions ws-row-actions">
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => handleRenameFolder(folder)}
                            >
                              Rename
                            </button>
                            <select
                              className="move-select"
                              aria-label={`Move folder ${folder.name}`}
                              defaultValue=""
                              onChange={(e) => {
                                if (e.target.value) handleMoveFolder(folder, e.target.value);
                                e.target.value = "";
                              }}
                            >
                              <option value="" disabled>
                                Move to...
                              </option>
                              <option value="__root__">Root</option>
                              {workspace.all_folders
                                .filter((f) => f.id !== folder.id)
                                .map((f) => (
                                  <option key={f.id} value={f.id}>
                                    {f.name}
                                  </option>
                                ))}
                            </select>
                            <button
                              type="button"
                              className="btn btn-subtle btn-sm ws-delete-btn"
                              onClick={() => handleDeleteFolder(folder)}
                            >
                              Delete
                            </button>
                          </div>
                        ) : (
                          <span className="muted-sm">Read only</span>
                        )}
                      </td>
                    </tr>
                  ))}

                  {workspace?.documents.map((doc) => (
                    <tr key={doc.id}>
                      <td>
                        <span className="ws-cell-strong">{doc.display_name}</span>
                        {doc.source_id && (
                          <div className="muted-sm">
                            Source: {doc.source_id} v{doc.source_revision}
                            {doc.replaces_source_revision != null
                              ? ` (replaces v${doc.replaces_source_revision})`
                              : ""}
                          </div>
                        )}
                      </td>
                      <td>
                        <div className="ws-status-pills">
                          <span className="badge ws-type-badge">
                            {doc.detected_file_type.toUpperCase()}
                          </span>
                          {doc.status === "staged_replacement" ? (
                            <span className="badge badge-staged">staged replacement</span>
                          ) : (
                            <span className="badge">{doc.status}</span>
                          )}
                        </div>
                      </td>
                      <td className="muted-sm ws-nowrap">{formatBytes(doc.size_bytes)}</td>
                      <td className="muted-sm ws-nowrap">
                        {new Date(doc.updated_at).toLocaleDateString()}
                      </td>
                      <td className="ws-col-actions">
                        <div className="row-actions ws-row-actions">
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() =>
                              setPreviewTarget({
                                id: doc.id,
                                display_name: doc.display_name,
                                detected_file_type: doc.detected_file_type,
                              })
                            }
                          >
                            Preview
                          </button>
                          <a
                            className="btn btn-secondary btn-sm"
                            href={api.downloadUrl(doc.id)}
                          >
                            Download
                          </a>
                          {canEdit && (
                            <button
                              type="button"
                              className="btn btn-primary btn-inline btn-sm"
                              disabled={creatingEditableId === doc.id}
                              onClick={() => handleCreateEditableCopy(doc)}
                            >
                              {creatingEditableId === doc.id ? "Opening..." : "Edit Copy"}
                            </button>
                          )}
                          {canModify && (
                            <>
                              <button
                                type="button"
                                className="btn btn-secondary btn-sm"
                                onClick={() => handleRenameDocument(doc)}
                              >
                                Rename
                              </button>
                              <select
                                className="move-select"
                                aria-label={`Move document ${doc.display_name}`}
                                defaultValue=""
                                onChange={(e) => {
                                  if (e.target.value) handleMoveDocument(doc, e.target.value);
                                  e.target.value = "";
                                }}
                              >
                                <option value="" disabled>
                                  Move to...
                                </option>
                                <option value="__root__">Root</option>
                                {workspace.all_folders.map((f) => (
                                  <option key={f.id} value={f.id}>
                                    {f.name}
                                  </option>
                                ))}
                              </select>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {previewTarget && (
        <DocumentPreviewModal
          target={previewTarget}
          onClose={() => setPreviewTarget(null)}
        />
      )}
    </section>
  );
}
