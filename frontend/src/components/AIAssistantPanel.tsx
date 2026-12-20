"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import type {
  AIActionType,
  AICaseInstructionItem,
  AIRequestItem,
  AISuggestionItem,
  DocumentItem,
  EditorBlock,
} from "@/lib/types";

interface AIAssistantPanelProps {
  matterId: string;
  editableDocId: string;
  activeBranchId: string | null;
  currentRevisionId: string | null;
  blocks: EditorBlock[];
  sourceDocs: DocumentItem[];
  canEdit: boolean;
  onRefreshAll: () => Promise<void>;
}

const STATUS_LABEL: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  retrying: "Retrying",
  waiting_for_review: "Waiting for review",
  accepted: "Accepted",
  rejected: "Rejected",
  cancelled: "Cancelled",
  failed: "Failed",
  stale: "Stale — fresh proposal required",
  pending: "Pending review",
  undone: "Undone",
  ignored: "Ignored",
};

export function AIAssistantPanel({
  matterId,
  editableDocId,
  activeBranchId,
  currentRevisionId,
  blocks,
  sourceDocs,
  canEdit,
  onRefreshAll,
}: AIAssistantPanelProps) {
  const [open, setOpen] = useState(false);
  const [requests, setRequests] = useState<AIRequestItem[]>([]);
  const [instructions, setInstructions] = useState<AICaseInstructionItem[]>([]);
  const [action, setAction] = useState<AIActionType>("identify_issues");
  const [selectedBlockId, setSelectedBlockId] = useState<string>("");
  const [comparisonSourceId, setComparisonSourceId] = useState<string>("");
  const [userPrompt, setUserPrompt] = useState<string>("");
  const [selectedInstructionIds, setSelectedInstructionIds] = useState<string[]>([]);
  const [newInsTitle, setNewInsTitle] = useState("");
  const [newInsBody, setNewInsBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAIState = useCallback(async () => {
    try {
      const [reqs, ins] = await Promise.all([
        api.listAIRequests(editableDocId),
        api.listAIInstructions(matterId),
      ]);
      setRequests(reqs);
      setInstructions(ins);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to load AI assistant state.");
    }
  }, [editableDocId, matterId]);

  useEffect(() => {
    if (open) {
      void loadAIState();
    }
  }, [open, loadAIState]);

  useEffect(() => {
    if (!selectedBlockId && blocks.length > 0) {
      const nonHeading = blocks.find((b) => b.kind === "paragraph" && b.text.trim().length > 0);
      setSelectedBlockId((nonHeading ?? blocks[0]).block_id);
    }
  }, [blocks, selectedBlockId]);

  async function handleSubmit() {
    if (!activeBranchId) {
      setError("Select an active branch before running AI assistance.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await api.submitAIRequest(editableDocId, {
        branch_id: activeBranchId,
        base_revision_id: currentRevisionId,
        action,
        selected_block_ids:
          action === "rewrite_text" && selectedBlockId ? [selectedBlockId] : [],
        instruction: userPrompt.trim() || null,
        case_instruction_ids: selectedInstructionIds,
        comparison_source_document_id:
          action === "compare_versions" && comparisonSourceId ? comparisonSourceId : null,
        execute_immediately: true,
      });
      setMessage("AI request completed using local deterministic engine (zero external calls).");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit AI request.");
    } finally {
      setBusy(false);
    }
  }

  async function handleAccept(sug: AISuggestionItem) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const resp = await api.acceptAISuggestion(sug.id, {
        accept_idempotency_key: `ui_accept_${sug.id}`,
      });
      setMessage(
        resp.replayed
          ? `Suggestion was already accepted (Rev ${resp.revision_number}).`
          : `Accepted suggestion into new immutable Rev ${resp.revision_number}.`,
      );
      await loadAIState();
      await onRefreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to accept suggestion.");
      await loadAIState();
    } finally {
      setBusy(false);
    }
  }

  async function handleReject(sug: AISuggestionItem) {
    setBusy(true);
    setError(null);
    try {
      await api.rejectAISuggestion(sug.id);
      setMessage("Suggestion rejected. Document unchanged.");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to reject suggestion.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUndo(sug: AISuggestionItem) {
    setBusy(true);
    setError(null);
    try {
      const resp = await api.undoAISuggestion(sug.id);
      setMessage(`Undid suggestion via new immutable Rev ${resp.undo_revision_number}.`);
      await loadAIState();
      await onRefreshAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to undo suggestion.");
    } finally {
      setBusy(false);
    }
  }

  async function handleCancel(reqId: string) {
    setBusy(true);
    setError(null);
    try {
      await api.cancelAIRequest(reqId);
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to cancel request.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRetry(reqId: string) {
    setBusy(true);
    setError(null);
    try {
      const retried = await api.retryAIRequest(reqId);
      await api.deliverAIReply(retried.id, { attempt_id: retried.active_attempt_id });
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to retry request.");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateInstruction() {
    if (!newInsTitle.trim() || !newInsBody.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api.createAIInstruction(matterId, {
        title: newInsTitle.trim(),
        body: newInsBody.trim(),
      });
      setNewInsTitle("");
      setNewInsBody("");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to save instruction.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteInstruction(id: string) {
    setBusy(true);
    setError(null);
    try {
      await api.deleteAIInstruction(matterId, id);
      setSelectedInstructionIds((prev) => prev.filter((item) => item !== id));
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to delete instruction.");
    } finally {
      setBusy(false);
    }
  }

  function renderEvidenceList(evidence: unknown) {
    const items = (evidence as Array<Record<string, unknown>>) ?? [];
    if (items.length === 0) return null;
    return (
      <div style={{ marginTop: "0.25rem", display: "grid", gap: "0.2rem" }}>
        {items.map((ev, i) => (
          <div key={i} className="muted-sm" style={{ fontSize: "0.78rem" }}>
            <span className="badge" style={{ marginRight: "0.3rem" }}>
              {String(ev.source_label ?? ev.source_id ?? "source")}
              {ev.source_revision !== null && ev.source_revision !== undefined
                ? ` rev ${String(ev.source_revision)}`
                : ""}
              {ev.superseded ? " (older version)" : ""}
            </span>
            {ev.quote ? <em>&ldquo;{String(ev.quote)}&rdquo;</em> : null}
          </div>
        ))}
      </div>
    );
  }

  function renderSuggestionBody(sug: AISuggestionItem) {
    const res = sug.result as Record<string, unknown>;
    const missingInfo = (res.missing_information as string[]) ?? [];
    const unknownItems = (res.unknown_items as string[]) ?? [];
    const sourceFacts = (res.source_facts as string[]) ?? [];
    const currencyMentions = (res.currency_mentions as Array<Record<string, unknown>>) ?? [];

    let mainBody: React.ReactNode = null;
    if (sug.action === "rewrite_text") {
      const changes = (res.proposed_changes as Array<Record<string, unknown>>) ?? [];
      mainBody = (
        <div style={{ display: "grid", gap: "0.5rem" }}>
          {changes.map((c, idx) => (
            <div key={idx} className="panel" style={{ padding: "0.6rem", background: "#f8fafc" }}>
              <div className="muted-sm">
                Block: <code>{String(c.block_id ?? "")}</code> &middot; Meaning preserved:{" "}
                <strong>{c.meaning_preserved ? "Yes" : "No — review carefully"}</strong>
              </div>
              <div style={{ marginTop: "0.35rem", fontSize: "0.9rem" }}>
                <strong>Original:</strong> {String(c.original_text ?? "")}
              </div>
              <div style={{ marginTop: "0.25rem", fontSize: "0.9rem", color: "#0f766e" }}>
                <strong>Proposed:</strong> {String(c.proposed_text ?? "")}
              </div>
              <div className="muted-sm" style={{ marginTop: "0.25rem" }}>
                {String(c.rationale ?? "")}
              </div>
              {renderEvidenceList(c.evidence)}
            </div>
          ))}
        </div>
      );
    } else if (sug.action === "summarize_document") {
      const points = (res.key_points as Array<Record<string, unknown>>) ?? [];
      const openQs = (res.open_questions as string[]) ?? [];
      const bilingual = (res.preserved_bilingual_lines as string[]) ?? [];
      mainBody = (
        <div style={{ fontSize: "0.9rem", display: "grid", gap: "0.4rem" }}>
          <div>{String(res.summary ?? "")}</div>
          {points.length > 0 && (
            <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
              {points.map((p, idx) => (
                <li key={idx} style={{ marginBottom: "0.25rem" }}>
                  <span className="badge" style={{ marginRight: "0.35rem" }}>
                    {String(p.epistemic_status ?? "source_fact")}
                  </span>
                  {String(p.statement ?? "")}
                  {renderEvidenceList(p.evidence)}
                </li>
              ))}
            </ul>
          )}
          {openQs.length > 0 && (
            <div className="muted-sm">
              <strong>Open questions:</strong> {openQs.join(" | ")}
            </div>
          )}
          {bilingual.length > 0 && (
            <div className="panel" style={{ padding: "0.45rem", background: "#f8fafc" }}>
              <div className="muted-sm" style={{ fontWeight: 600 }}>
                Preserved Hindi / bilingual text ({bilingual.length}):
              </div>
              <ul style={{ margin: "0.25rem 0 0", paddingLeft: "1.2rem", fontSize: "0.85rem" }}>
                {bilingual.slice(0, 6).map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      );
    } else if (sug.action === "identify_issues") {
      const issues = (res.issues as Array<Record<string, unknown>>) ?? [];
      mainBody = (
        <div style={{ display: "grid", gap: "0.4rem", fontSize: "0.9rem" }}>
          {issues.length === 0 ? (
            <div className="muted-sm">No issues flagged in the current authorized context.</div>
          ) : (
            issues.map((iss, idx) => (
              <div key={idx} className="panel" style={{ padding: "0.5rem" }}>
                <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap", alignItems: "center" }}>
                  <span className="badge">{String(iss.severity ?? "")}</span>
                  <span className="badge">{String(iss.epistemic_status ?? "")}</span>
                  <strong>{String(iss.title ?? "")}</strong>
                </div>
                <div className="muted-sm" style={{ marginTop: "0.2rem" }}>
                  {String(iss.description ?? "")}
                </div>
                {renderEvidenceList(iss.evidence)}
              </div>
            ))
          )}
        </div>
      );
    } else if (sug.action === "compare_versions") {
      const diffs = (res.differences as Array<Record<string, unknown>>) ?? [];
      const reordered = (res.reordered_clauses as string[]) ?? [];
      mainBody = (
        <div style={{ display: "grid", gap: "0.35rem", fontSize: "0.9rem" }}>
          {reordered.length > 0 && (
            <div className="muted-sm">
              <strong>Reordered clauses:</strong> {reordered.join("; ")}
            </div>
          )}
          {diffs.map((d, idx) => (
            <div key={idx} className="panel" style={{ padding: "0.45rem" }}>
              <span className="badge" style={{ marginRight: "0.4rem" }}>
                {String(d.change_type ?? "")}
              </span>
              {String(d.summary ?? "")}
            </div>
          ))}
        </div>
      );
    }

    return (
      <div style={{ display: "grid", gap: "0.45rem" }}>
        {mainBody}
        {sug.warnings.length > 0 && (
          <div className="muted-sm" style={{ fontSize: "0.8rem", color: "#92400e" }}>
            <strong>Warnings:</strong> {sug.warnings.join(" | ")}
          </div>
        )}
        {missingInfo.length > 0 && (
          <div className="muted-sm" style={{ fontSize: "0.82rem" }}>
            <strong>Missing information:</strong> {missingInfo.join(" | ")}
          </div>
        )}
        {unknownItems.length > 0 && (
          <div className="muted-sm" style={{ fontSize: "0.82rem" }}>
            <strong>Unknown / undecided:</strong> {unknownItems.join(" | ")}
          </div>
        )}
        {sourceFacts.length > 0 && sug.action !== "summarize_document" && (
          <div className="muted-sm" style={{ fontSize: "0.8rem" }}>
            <strong>Source facts:</strong> {sourceFacts.join(" | ")}
          </div>
        )}
        {currencyMentions.length > 0 && (
          <div className="muted-sm" style={{ fontSize: "0.8rem" }}>
            <strong>Amounts detected:</strong>{" "}
            {currencyMentions
              .map((m) => `${String(m.raw ?? "")} (${String(m.format ?? "standard")})`)
              .join(", ")}
          </div>
        )}
      </div>
    );
  }

  return (
    <section className="panel" style={{ marginBottom: "1rem" }}>
      <div className="workspace-header">
        <div>
          <h3 style={{ margin: 0, fontSize: "1.02rem" }}>
            AI Legal Document Assistant
          </h3>
          <p className="muted-sm" style={{ margin: "0.15rem 0 0" }}>
            <strong>Local rule-based deterministic prototype — no generative LLM.</strong> Runs locally with zero external API calls. Never modifies the document without explicit human acceptance.
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => setOpen((v) => !v)}>
          {open ? "Hide AI Panel" : "Open AI Assistant"}
        </button>
      </div>

      {open && (
        <div style={{ marginTop: "0.9rem", display: "grid", gap: "0.9rem" }}>
          {error && <div className="alert-error" role="alert">{error}</div>}
          {message && <div className="alert-success" role="status">{message}</div>}

          {/* Action composer */}
          <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
            <select
              value={action}
              onChange={(e) => setAction(e.target.value as AIActionType)}
              aria-label="AI action"
            >
              <option value="identify_issues">Identify clauses &amp; issues</option>
              <option value="summarize_document">Summarize document</option>
              <option value="compare_versions">Compare with source version</option>
              {canEdit && <option value="rewrite_text">Rewrite selected block</option>}
            </select>

            {action === "rewrite_text" && (
              <select
                value={selectedBlockId}
                onChange={(e) => setSelectedBlockId(e.target.value)}
                aria-label="Target block"
              >
                {blocks.map((b) => (
                  <option key={b.block_id} value={b.block_id}>
                    {b.block_id}: {b.text.slice(0, 48)}
                  </option>
                ))}
              </select>
            )}

            {action === "compare_versions" && (
              <select
                value={comparisonSourceId}
                onChange={(e) => setComparisonSourceId(e.target.value)}
                aria-label="Comparison source document"
              >
                <option value="">Select source to compare…</option>
                {sourceDocs.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.display_name} ({s.source_id ?? s.id} rev {s.source_revision ?? 1}, {s.status})
                  </option>
                ))}
              </select>
            )}

            <input
              type="text"
              placeholder="Optional instruction (e.g., clearer without changing amount)"
              value={userPrompt}
              onChange={(e) => setUserPrompt(e.target.value)}
              style={{ flex: "1 1 220px" }}
            />

            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void handleSubmit()}>
              Run AI Action
            </button>
          </div>

          {/* Case instructions (CONTEXT_REMOVED support) */}
          <div style={{ borderTop: "1px solid #e2e8f0", paddingTop: "0.7rem" }}>
            <div className="muted-sm" style={{ fontWeight: 600, marginBottom: "0.35rem" }}>
              Case Instructions (encrypted, versioned context)
            </div>
            {instructions.length > 0 && (
              <div style={{ display: "grid", gap: "0.3rem", marginBottom: "0.5rem" }}>
                {instructions.map((ins) => (
                  <div key={ins.id} style={{ display: "flex", gap: "0.5rem", alignItems: "center", fontSize: "0.85rem" }}>
                    <input
                      type="checkbox"
                      checked={selectedInstructionIds.includes(ins.id)}
                      onChange={(e) =>
                        setSelectedInstructionIds((prev) =>
                          e.target.checked ? [...prev, ins.id] : prev.filter((id) => id !== ins.id),
                        )
                      }
                    />
                    <span>
                      <strong>{ins.title}</strong> (v{ins.version}): {ins.body}
                    </span>
                    {canEdit && (
                      <button
                        type="button"
                        className="btn btn-secondary"
                        style={{ padding: "0.15rem 0.45rem", fontSize: "0.75rem" }}
                        onClick={() => void handleDeleteInstruction(ins.id)}
                      >
                        Delete
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
            {canEdit && (
              <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                <input
                  type="text"
                  placeholder="Instruction title"
                  value={newInsTitle}
                  onChange={(e) => setNewInsTitle(e.target.value)}
                />
                <input
                  type="text"
                  placeholder="Instruction details"
                  value={newInsBody}
                  onChange={(e) => setNewInsBody(e.target.value)}
                  style={{ flex: "1 1 200px" }}
                />
                <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void handleCreateInstruction()}>
                  Add Instruction
                </button>
              </div>
            )}
          </div>

          {/* Requests & suggestions list */}
          <div style={{ display: "grid", gap: "0.6rem" }}>
            {requests.length === 0 ? (
              <p className="muted-sm" style={{ margin: 0 }}>
                No AI requests for this document yet.
              </p>
            ) : (
              requests.map((req) => (
                <div key={req.id} className="panel" style={{ padding: "0.7rem" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
                    <div style={{ display: "flex", gap: "0.4rem", alignItems: "center", flexWrap: "wrap" }}>
                      <strong>{req.action}</strong>
                      <span className="badge">{STATUS_LABEL[req.status] ?? req.status}</span>
                      <span className="muted-sm">attempt #{req.active_attempt_number}</span>
                      {req.is_stale && <span className="badge">Stale context</span>}
                      {req.context_changed && <span className="badge">Instruction changed</span>}
                    </div>
                    <div style={{ display: "flex", gap: "0.35rem" }}>
                      {["queued", "running", "waiting_for_review"].includes(req.status) && (
                        <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void handleCancel(req.id)}>
                          Cancel
                        </button>
                      )}
                      {["failed", "cancelled", "stale"].includes(req.status) && (
                        <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void handleRetry(req.id)}>
                          Retry
                        </button>
                      )}
                    </div>
                  </div>

                  {req.suggestions.map((sug) => (
                    <div key={sug.id} style={{ marginTop: "0.55rem" }}>
                      {renderSuggestionBody(sug)}
                      <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.45rem", flexWrap: "wrap", alignItems: "center" }}>
                        <span className="muted-sm">
                          Uncertainty: <strong>{sug.uncertainty_level}</strong> &middot; Prompt v{sug.prompt_version} &middot; Decision:{" "}
                          <strong>{STATUS_LABEL[sug.decision] ?? sug.decision}</strong>
                        </span>
                        {canEdit && sug.action === "rewrite_text" && sug.decision === "pending" && !sug.is_stale && !sug.context_changed && (
                          <>
                            <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void handleAccept(sug)}>
                              Accept Suggestion
                            </button>
                            <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void handleReject(sug)}>
                              Reject
                            </button>
                          </>
                        )}
                        {canEdit && sug.decision === "accepted" && (
                          <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void handleUndo(sug)}>
                            Undo
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </section>
  );
}
