"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import type { EditableDocumentSummary } from "@/lib/types";

interface EditableDocumentsPanelProps {
  matterId: string;
  canEdit: boolean;
}

export function EditableDocumentsPanel({
  matterId,
  canEdit,
}: EditableDocumentsPanelProps) {
  const router = useRouter();
  const [drafts, setDrafts] = useState<EditableDocumentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [newTitle, setNewTitle] = useState("");
  const [creating, setCreating] = useState(false);

  const loadDrafts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const items = await api.listEditableDocuments(matterId);
      setDrafts(items);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to load editable drafts.",
      );
    } finally {
      setLoading(false);
    }
  }, [matterId]);

  useEffect(() => {
    loadDrafts();
  }, [loadDrafts]);

  async function handleCreateBlank(e: FormEvent) {
    e.preventDefault();
    const title = newTitle.trim();
    if (!title) return;
    setCreating(true);
    setError(null);
    try {
      const created = await api.createEditableDocument(matterId, title);
      setNewTitle("");
      router.push(`/matters/${encodeURIComponent(matterId)}/editor/${encodeURIComponent(created.id)}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create draft.");
    } finally {
      setCreating(false);
    }
  }

  return (
    <section className="panel ws-panel" aria-labelledby="editable-drafts-heading">
      <div className="ws-panel-header">
        <div>
          <h2 id="editable-drafts-heading" className="ws-panel-title">
            Editable Drafts &amp; Revisions
          </h2>
          <p className="ws-panel-subtitle">
            Separate from immutable uploaded originals. Open a draft to edit, branch, request
            review, or merge changes.
          </p>
        </div>

        {canEdit && (
          <form onSubmit={handleCreateBlank} className="ws-inline-create">
            <input
              type="text"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="New draft title..."
              aria-label="New draft title"
              className="ws-input"
              disabled={creating}
            />
            <button
              type="submit"
              className="btn btn-primary btn-inline btn-sm"
              disabled={creating || !newTitle.trim()}
            >
              {creating ? (
                <>
                  <span className="spinner" aria-hidden="true" />
                  <span>Creating...</span>
                </>
              ) : (
                "New draft"
              )}
            </button>
          </form>
        )}
      </div>

      {error && (
        <div className="alert-error ws-alert" role="alert">
          {error}
        </div>
      )}

      {loading ? (
        <div className="ws-loading" role="status" aria-live="polite">
          <span className="spinner" aria-hidden="true" />
          <span>Loading editable drafts...</span>
        </div>
      ) : drafts.length === 0 ? (
        <div className="ws-empty">
          <p className="ws-empty-title">No editable drafts yet</p>
          <p className="ws-empty-text">
            {canEdit
              ? 'Create a new draft above or click "Edit Copy" on any uploaded document below to begin drafting and branching.'
              : "No editable drafts have been created for this matter yet."}
          </p>
        </div>
      ) : (
        <div className="table-scroll">
          <table className="table ws-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Origin</th>
                <th>Revision</th>
                <th>Updated</th>
                <th className="ws-col-actions">Actions</th>
              </tr>
            </thead>
            <tbody>
              {drafts.map((draft) => (
                <tr key={draft.id}>
                  <td>
                    <span className="ws-cell-strong">{draft.title}</span>
                  </td>
                  <td className="muted-sm">
                    {draft.source_display_name
                      ? `${draft.source_display_name}${draft.source_revision != null ? ` (v${draft.source_revision})` : ""}`
                      : "Blank draft"}
                  </td>
                  <td>
                    <span className="badge badge-accent">
                      Rev {draft.current_revision_number}
                    </span>
                  </td>
                  <td className="muted-sm ws-nowrap">
                    {new Date(draft.updated_at).toLocaleString()}
                  </td>
                  <td className="ws-col-actions">
                    <Link
                      href={`/matters/${encodeURIComponent(matterId)}/editor/${encodeURIComponent(draft.id)}`}
                      className="btn btn-secondary btn-sm"
                    >
                      Open editor &rarr;
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
