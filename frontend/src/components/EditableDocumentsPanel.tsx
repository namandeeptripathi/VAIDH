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
    <section className="panel" style={{ marginBottom: "1.25rem" }}>
      <div className="workspace-header">
        <div>
          <h2 style={{ margin: 0, fontSize: "1.15rem" }}>Editable Drafts &amp; Revisions</h2>
          <p className="muted-sm" style={{ margin: "0.15rem 0 0" }}>
            Separate from immutable uploaded originals. Every save creates an encrypted, immutable revision.
          </p>
        </div>

        {canEdit && (
          <form onSubmit={handleCreateBlank} className="inline-form">
            <input
              type="text"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="New draft title"
              aria-label="New draft title"
            />
            <button type="submit" className="btn btn-secondary btn-sm" disabled={creating}>
              {creating ? "Creating..." : "New draft"}
            </button>
          </form>
        )}
      </div>

      {error && (
        <div className="alert-error" role="alert" style={{ marginTop: "0.75rem" }}>
          {error}
        </div>
      )}

      {loading ? (
        <p className="muted-sm" style={{ marginTop: "0.75rem" }}>
          Loading editable drafts...
        </p>
      ) : drafts.length === 0 ? (
        <p className="muted-sm" style={{ marginTop: "0.75rem" }}>
          No editable drafts yet. Click &ldquo;Edit Copy&rdquo; on any uploaded document above or create a new draft.
        </p>
      ) : (
        <table className="table" style={{ marginTop: "0.75rem" }}>
          <thead>
            <tr>
              <th>Title</th>
              <th>Origin</th>
              <th>Current Revision</th>
              <th>Updated</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {drafts.map((draft) => (
              <tr key={draft.id}>
                <td>
                  <strong>{draft.title}</strong>
                </td>
                <td className="muted-sm">
                  {draft.source_display_name
                    ? `${draft.source_display_name}${draft.source_revision != null ? ` (v${draft.source_revision})` : ""}`
                    : "Blank draft"}
                </td>
                <td>
                  <span className="badge">Rev {draft.current_revision_number}</span>
                </td>
                <td className="muted-sm">
                  {new Date(draft.updated_at).toLocaleString()}
                </td>
                <td>
                  <Link
                    href={`/matters/${encodeURIComponent(matterId)}/editor/${encodeURIComponent(draft.id)}`}
                    className="btn btn-secondary btn-sm"
                  >
                    Open editor
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
