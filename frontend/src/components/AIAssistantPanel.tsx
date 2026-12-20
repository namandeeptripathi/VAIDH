"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import { getBlockAnchorLabel, getBlockDisplayLabel } from "@/lib/editorBlocks";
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
  embedded?: boolean;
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

const ACTION_LABEL: Record<AIActionType, string> = {
  identify_issues: "Identify clauses & issues",
  summarize_document: "Summarize document",
  compare_versions: "Compare with source version",
  rewrite_text: "Rewrite selected block",
};

function getStatusBadgeClass(status: string): string {
  switch (status) {
    case "accepted":
      return "badge badge-saved";
    case "rejected":
    case "failed":
    case "cancelled":
      return "badge badge-conflict";
    case "pending":
    case "waiting_for_review":
    case "stale":
    case "retrying":
      return "badge badge-staged";
    default:
      return "badge";
  }
}

export function AIAssistantPanel({
  matterId,
  editableDocId,
  activeBranchId,
  currentRevisionId,
  blocks,
  sourceDocs,
  canEdit,
  onRefreshAll,
  embedded = false,
}: AIAssistantPanelProps) {
  const [open, setOpen] = useState(embedded);
  const [loadingInitial, setLoadingInitial] = useState(false);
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
  const [submittingAction, setSubmittingAction] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAIState = useCallback(
    async (opts?: { initial?: boolean }) => {
      if (opts?.initial) setLoadingInitial(true);
      try {
        const [reqs, ins] = await Promise.all([
          api.listAIRequests(editableDocId),
          api.listAIInstructions(matterId),
        ]);
        setRequests(reqs);
        setInstructions(ins);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Unable to load AI assistant state.");
      } finally {
        if (opts?.initial) setLoadingInitial(false);
      }
    },
    [editableDocId, matterId],
  );

  useEffect(() => {
    if (open) {
      void loadAIState({ initial: true });
    }
  }, [open, loadAIState]);

  useEffect(() => {
    if (!selectedBlockId && blocks.length > 0) {
      const nonHeading = blocks.find((b) => b.kind === "paragraph" && b.text.trim().length > 0);
      setSelectedBlockId((nonHeading ?? blocks[0]).block_id);
    }
  }, [blocks, selectedBlockId]);

  async function handleSubmit(e?: FormEvent) {
    if (e) e.preventDefault();
    if (busy) return;
    if (!activeBranchId) {
      setError("Select an active branch before running AI assistance.");
      return;
    }
    setBusy(true);
    setSubmittingAction(true);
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
      setSubmittingAction(false);
    }
  }

  async function handleAccept(sug: AISuggestionItem) {
    if (busy) return;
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
    if (busy) return;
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
    if (busy) return;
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
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.cancelAIRequest(reqId);
      setMessage("Request cancelled.");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to cancel request.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRetry(reqId: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const retried = await api.retryAIRequest(reqId);
      await api.deliverAIReply(retried.id, { attempt_id: retried.active_attempt_id });
      setMessage("Request retried using local deterministic engine.");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to retry request.");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateInstruction(e?: FormEvent) {
    if (e) e.preventDefault();
    if (busy) return;
    if (!newInsTitle.trim() || !newInsBody.trim()) {
      setError("Enter both an instruction title and details before saving.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await api.createAIInstruction(matterId, {
        title: newInsTitle.trim(),
        body: newInsBody.trim(),
      });
      setNewInsTitle("");
      setNewInsBody("");
      setMessage("Case instruction saved (encrypted and versioned).");
      await loadAIState();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to save instruction.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteInstruction(id: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.deleteAIInstruction(matterId, id);
      setSelectedInstructionIds((prev) => prev.filter((item) => item !== id));
      setMessage("Case instruction deleted.");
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
      <div className="ai-evidence-list">
        {items.map((ev, i) => (
          <div key={i} className="ai-evidence-item">
            <span className="badge">
              {String(ev.source_label ?? ev.source_id ?? "source")}
              {ev.source_revision !== null && ev.source_revision !== undefined
                ? ` rev ${String(ev.source_revision)}`
                : ""}
              {ev.superseded ? " (older version)" : ""}
            </span>
            {ev.quote ? <em className="ai-evidence-quote">&ldquo;{String(ev.quote)}&rdquo;</em> : null}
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
        <div className="ai-output-stack">
          {changes.map((c, idx) => (
            <div key={idx} className="ai-change-card">
              <div className="ai-change-meta">
                <span>
                  Target:{" "}
                  <strong>
                    {getBlockAnchorLabel(String(c.block_id ?? ""), blocks) ?? "Selected section"}
                  </strong>
                </span>
                <span className={c.meaning_preserved ? "badge badge-saved" : "badge badge-staged"}>
                  {c.meaning_preserved ? "Meaning preserved" : "Review carefully"}
                </span>
              </div>
              <div className="ai-diff-block ai-diff-original">
                <span className="ai-diff-label">Original</span>
                <p className="ai-diff-text">{String(c.original_text ?? "")}</p>
              </div>
              <div className="ai-diff-block ai-diff-proposed">
                <span className="ai-diff-label">Proposed</span>
                <p className="ai-diff-text">{String(c.proposed_text ?? "")}</p>
              </div>
              <div className="ai-rationale">{String(c.rationale ?? "")}</div>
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
        <div className="ai-output-stack ai-readable">
          <p className="ai-summary-lead">{String(res.summary ?? "")}</p>
          {points.length > 0 && (
            <ul className="ai-point-list">
              {points.map((p, idx) => (
                <li key={idx} className="ai-point-item">
                  <span className="badge ai-point-badge">
                    {String(p.epistemic_status ?? "source_fact")}
                  </span>
                  <span>{String(p.statement ?? "")}</span>
                  {renderEvidenceList(p.evidence)}
                </li>
              ))}
            </ul>
          )}
          {openQs.length > 0 && (
            <div className="ai-meta-callout">
              <strong>Open questions:</strong> {openQs.join(" | ")}
            </div>
          )}
          {bilingual.length > 0 && (
            <div className="ai-bilingual-box">
              <div className="ai-bilingual-title">
                Preserved Hindi / bilingual text ({bilingual.length})
              </div>
              <ul className="ai-bilingual-list">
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
        <div className="ai-output-stack ai-readable">
          {issues.length === 0 ? (
            <div className="muted-sm">No issues flagged in the current authorized context.</div>
          ) : (
            issues.map((iss, idx) => (
              <div key={idx} className="ai-issue-card">
                <div className="ai-issue-header">
                  <span className="badge badge-staged">{String(iss.severity ?? "")}</span>
                  <span className="badge">{String(iss.epistemic_status ?? "")}</span>
                  <strong className="ai-issue-title">{String(iss.title ?? "")}</strong>
                </div>
                <p className="ai-issue-desc">{String(iss.description ?? "")}</p>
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
        <div className="ai-output-stack ai-readable">
          {reordered.length > 0 && (
            <div className="ai-meta-callout">
              <strong>Reordered clauses:</strong> {reordered.join("; ")}
            </div>
          )}
          {diffs.map((d, idx) => (
            <div key={idx} className="ai-issue-card">
              <span className="badge ai-point-badge">{String(d.change_type ?? "")}</span>
              <span>{String(d.summary ?? "")}</span>
            </div>
          ))}
        </div>
      );
    }

    return (
      <div className="ai-output-stack">
        {mainBody}
        {sug.warnings.length > 0 && (
          <div className="ai-warnings-box" role="note">
            <strong>Warnings:</strong> {sug.warnings.join(" | ")}
          </div>
        )}
        {missingInfo.length > 0 && (
          <div className="ai-meta-callout">
            <strong>Missing information:</strong> {missingInfo.join(" | ")}
          </div>
        )}
        {unknownItems.length > 0 && (
          <div className="ai-meta-callout">
            <strong>Unknown / undecided:</strong> {unknownItems.join(" | ")}
          </div>
        )}
        {sourceFacts.length > 0 && sug.action !== "summarize_document" && (
          <div className="ai-meta-callout">
            <strong>Source facts:</strong> {sourceFacts.join(" | ")}
          </div>
        )}
        {currencyMentions.length > 0 && (
          <div className="ai-meta-callout">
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
    <section
      className={embedded ? "ai-panel ai-panel--embedded" : "panel ai-panel ai-panel--compact"}
      aria-labelledby="ai-assistant-heading"
    >
      {!embedded && (
        <div className="ai-header ai-header--compact">
          <div className="ai-header-copy ai-header-copy--inline">
            <div className="ai-title-row">
              <h3 id="ai-assistant-heading" className="ai-title">
                AI Legal Document Assistant
              </h3>
              <span className="badge badge-accent">Local rule-based</span>
            </div>
            <p className="ai-subtitle ai-subtitle--compact">
              Deterministic local prototype — zero external calls; human acceptance required.
            </p>
          </div>
          <button
            type="button"
            className={`btn ${open ? "btn-secondary" : "btn-primary btn-inline"} btn-sm`}
            aria-expanded={open}
            aria-controls="ai-assistant-body"
            onClick={() => setOpen((v) => !v)}
          >
            {open ? "Hide AI Panel" : "Open AI Assistant"}
          </button>
        </div>
      )}

      {(embedded || open) && (
        <div id="ai-assistant-body" className="ai-body" aria-busy={busy || loadingInitial}>
          {error && (
            <div className="alert-error" role="alert">
              {error}
            </div>
          )}
          {message && (
            <div className="alert-success" role="status" aria-live="polite">
              {message}
            </div>
          )}

          {/* Action composer */}
          <form onSubmit={handleSubmit} className="ai-composer-card">
            <div className="ai-composer-grid">
              <div className="ai-field">
                <label htmlFor="ai-action-select" className="brm-label">
                  Action
                </label>
                <select
                  id="ai-action-select"
                  value={action}
                  onChange={(e) => setAction(e.target.value as AIActionType)}
                  className="brm-select"
                  disabled={busy}
                >
                  <option value="identify_issues">{ACTION_LABEL.identify_issues}</option>
                  <option value="summarize_document">{ACTION_LABEL.summarize_document}</option>
                  <option value="compare_versions">{ACTION_LABEL.compare_versions}</option>
                  {canEdit && <option value="rewrite_text">{ACTION_LABEL.rewrite_text}</option>}
                </select>
              </div>

              {action === "rewrite_text" && (
                <div className="ai-field">
                  <label htmlFor="ai-block-select" className="brm-label">
                    Target block
                  </label>
                  <select
                    id="ai-block-select"
                    value={selectedBlockId}
                    onChange={(e) => setSelectedBlockId(e.target.value)}
                    className="brm-select"
                    disabled={busy}
                  >
                    {blocks.map((b, idx) => (
                      <option key={b.block_id} value={b.block_id}>
                        {getBlockDisplayLabel(b, idx)}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {action === "compare_versions" && (
                <div className="ai-field">
                  <label htmlFor="ai-source-select" className="brm-label">
                    Comparison source
                  </label>
                  <select
                    id="ai-source-select"
                    value={comparisonSourceId}
                    onChange={(e) => setComparisonSourceId(e.target.value)}
                    className="brm-select"
                    disabled={busy}
                  >
                    <option value="">Select source to compare…</option>
                    {sourceDocs.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.display_name} ({s.source_id ?? s.id} rev {s.source_revision ?? 1},{" "}
                        {s.status})
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="ai-field ai-field-grow">
                <label htmlFor="ai-instruction-input" className="brm-label">
                  Optional guidance
                </label>
                <input
                  id="ai-instruction-input"
                  type="text"
                  placeholder="e.g., clearer without changing amount"
                  value={userPrompt}
                  onChange={(e) => setUserPrompt(e.target.value)}
                  className="brm-input"
                  disabled={busy}
                />
              </div>

              <button
                type="submit"
                className="btn btn-primary btn-inline btn-sm ai-run-btn"
                disabled={busy || !activeBranchId}
              >
                {submittingAction ? (
                  <>
                    <span className="spinner" aria-hidden="true" />
                    <span>Running…</span>
                  </>
                ) : (
                  "Run AI Action"
                )}
              </button>
            </div>
            {!activeBranchId && (
              <p className="ai-hint">Select an active branch above to run local analysis.</p>
            )}
          </form>

          {/* Case instructions (CONTEXT_REMOVED support) */}
          <div className="ai-instructions">
            <div className="ai-instructions-header">
              <div className="brm-subsection-title">Case Instructions</div>
              <span className="badge">AES-256-GCM &middot; Versioned context</span>
            </div>

            {loadingInitial ? (
              <div className="ws-loading" role="status" aria-live="polite">
                <span className="spinner" aria-hidden="true" />
                <span>Loading saved instructions…</span>
              </div>
            ) : instructions.length === 0 ? (
              <p className="muted-sm ai-empty">
                No saved case instructions yet. Instructions you add are encrypted, versioned, and
                optionally included in local runs.
              </p>
            ) : (
              <div className="ai-instruction-list">
                {instructions.map((ins) => (
                  <div key={ins.id} className="ai-instruction-item">
                    <label className="ai-instruction-label">
                      <input
                        type="checkbox"
                        checked={selectedInstructionIds.includes(ins.id)}
                        disabled={busy}
                        onChange={(e) =>
                          setSelectedInstructionIds((prev) =>
                            e.target.checked
                              ? [...prev, ins.id]
                              : prev.filter((id) => id !== ins.id),
                          )
                        }
                      />
                      <span className="ai-instruction-copy">
                        <strong>{ins.title}</strong>{" "}
                        <span className="ai-instruction-version">v{ins.version}</span>
                        <span className="ai-instruction-body">{ins.body}</span>
                      </span>
                    </label>
                    {canEdit && (
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm ws-delete-btn"
                        aria-label={`Delete instruction ${ins.title}`}
                        disabled={busy}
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
              <form onSubmit={handleCreateInstruction} className="ai-instruction-form">
                <input
                  type="text"
                  aria-label="New instruction title"
                  placeholder="Instruction title"
                  value={newInsTitle}
                  onChange={(e) => setNewInsTitle(e.target.value)}
                  className="brm-input"
                  disabled={busy}
                  required
                />
                <input
                  type="text"
                  aria-label="New instruction details"
                  placeholder="Instruction details"
                  value={newInsBody}
                  onChange={(e) => setNewInsBody(e.target.value)}
                  className="brm-input ai-prompt-input"
                  disabled={busy}
                  required
                />
                <button
                  type="submit"
                  className="btn btn-secondary btn-sm"
                  disabled={busy || !newInsTitle.trim() || !newInsBody.trim()}
                >
                  Add Instruction
                </button>
              </form>
            )}
          </div>

          {/* Requests & suggestions list */}
          <div className="ai-requests">
            <div className="brm-subsection-title">Requests &amp; Suggestions ({requests.length})</div>

            {loadingInitial ? (
              <div className="ws-loading" role="status" aria-live="polite">
                <span className="spinner" aria-hidden="true" />
                <span>Loading AI history…</span>
              </div>
            ) : requests.length === 0 ? (
              <div className="ws-empty ai-empty-box">
                <p className="ws-empty-title">No AI requests yet</p>
                <p className="ws-empty-text">
                  Choose an action above to run local rule-based analysis or drafting assistance.
                  Results never modify the document automatically.
                </p>
              </div>
            ) : (
              requests.map((req) => (
                <div key={req.id} className="ai-request-card">
                  <div className="ai-request-top">
                    <div className="ai-request-meta">
                      <strong>{ACTION_LABEL[req.action] ?? req.action}</strong>
                      <span className={getStatusBadgeClass(req.status)}>
                        {STATUS_LABEL[req.status] ?? req.status}
                      </span>
                      <span className="muted-sm">attempt #{req.active_attempt_number}</span>
                      {req.is_stale && <span className="badge badge-staged">Stale context</span>}
                      {req.context_changed && (
                        <span className="badge badge-staged">Instruction changed</span>
                      )}
                    </div>
                    <div className="brm-actions">
                      {["queued", "running", "waiting_for_review"].includes(req.status) && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={busy}
                          onClick={() => void handleCancel(req.id)}
                        >
                          Cancel
                        </button>
                      )}
                      {["failed", "cancelled", "stale"].includes(req.status) && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={busy}
                          onClick={() => void handleRetry(req.id)}
                        >
                          Retry
                        </button>
                      )}
                    </div>
                  </div>

                  {req.suggestions.map((sug) => (
                    <div key={sug.id} className="ai-suggestion-wrap">
                      {renderSuggestionBody(sug)}
                      <div className="ai-suggestion-footer">
                        <div className="ai-suggestion-meta">
                          <span className={getStatusBadgeClass(sug.decision)}>
                            {STATUS_LABEL[sug.decision] ?? sug.decision}
                          </span>
                          <span className="muted-sm">
                            Uncertainty: <strong>{sug.uncertainty_level}</strong> &middot; Prompt v
                            {sug.prompt_version}
                          </span>
                        </div>
                        <div className="brm-actions">
                          {canEdit &&
                            sug.action === "rewrite_text" &&
                            sug.decision === "pending" &&
                            !sug.is_stale &&
                            !sug.context_changed && (
                              <>
                                <button
                                  type="button"
                                  className="btn btn-approve btn-sm"
                                  disabled={busy}
                                  title="Creates a new immutable revision with this proposed text"
                                  onClick={() => void handleAccept(sug)}
                                >
                                  Accept Suggestion
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-sm"
                                  disabled={busy}
                                  onClick={() => void handleReject(sug)}
                                >
                                  Reject
                                </button>
                              </>
                            )}
                          {canEdit && sug.decision === "accepted" && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              disabled={busy}
                              title="Reverts via a new immutable revision"
                              onClick={() => void handleUndo(sug)}
                            >
                              Undo
                            </button>
                          )}
                        </div>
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
