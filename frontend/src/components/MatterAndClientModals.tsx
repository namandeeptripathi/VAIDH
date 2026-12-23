"use client";

import { FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import {
  createLatestRequestGuard,
  validateClientCreate,
  validateMatterCreate,
} from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";
import { formatLabel } from "@/lib/format";
import type { ClientSummary, FirmSummary, MatterDetail } from "@/lib/types";

interface CreateClientModalProps {
  eligibleFirms: FirmSummary[];
  initialFirmId?: string;
  onClose: () => void;
  onCreated: (client: ClientSummary) => void;
}

export function CreateClientModal({
  eligibleFirms,
  initialFirmId,
  onClose,
  onCreated,
}: CreateClientModalProps) {
  const id = useId();
  const [firmId, setFirmId] = useState(
    initialFirmId || eligibleFirms[0]?.id || "",
  );
  const [name, setName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !submitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, submitting]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setError(null);

    const validated = validateClientCreate({
      name,
      firmId: eligibleFirms.length > 1 ? firmId : eligibleFirms[0]?.id,
    });
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    setSubmitting(true);
    try {
      const created = await api.createClient(validated.value);
      onCreated(created);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to create client right now. Please try again.",
      );
      setSubmitting(false);
    }
  }

  const activeFirm = eligibleFirms.find((f) => f.id === firmId) ?? eligibleFirms[0];
  const firmInputId = `${id}-firm`;
  const nameInputId = `${id}-name`;
  const errorId = `${id}-error`;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${id}-title`}
      onClick={(e) => {
        if (e.target === e.currentTarget && !submitting) {
          onClose();
        }
      }}
    >
      <div className="modal-panel vd-modal-panel vd-modal-panel--narrow">
        <div className="modal-header vd-modal-header">
          <div>
            <p className="vd-eyebrow vd-eyebrow--compact">
              <span className="vd-eyebrow-rule" aria-hidden="true" />
              Client register
            </p>
            <h2 id={`${id}-title`} className="vd-modal-title">
              Add client
            </h2>
          </div>
          <button
            type="button"
            className="vd-secondary-btn"
            disabled={submitting}
            onClick={onClose}
          >
            Close
          </button>
        </div>

        <form onSubmit={handleSubmit} className="modal-body vd-modal-form" noValidate>
          {error && (
            <div id={errorId} className="alert-error" role="alert">
              {error}
            </div>
          )}

          {eligibleFirms.length > 1 ? (
            <div className="vd-modal-field">
              <label htmlFor={firmInputId} className="vd-modal-label">
                Firm workspace
              </label>
              <select
                id={firmInputId}
                className="vd-modal-input"
                value={firmId}
                disabled={submitting}
                onChange={(e) => setFirmId(e.target.value)}
              >
                {eligibleFirms.map((firm) => (
                  <option key={firm.id} value={firm.id}>
                    {firm.name} ({formatLabel(firm.role)})
                  </option>
                ))}
              </select>
            </div>
          ) : activeFirm ? (
            <div className="vd-modal-meta">
              Firm workspace: <strong>{activeFirm.name}</strong> &middot; Your role:{" "}
              <strong>{formatLabel(activeFirm.role)}</strong>
            </div>
          ) : null}

          <div className="vd-modal-field">
            <label htmlFor={nameInputId} className="vd-modal-label">
              Client name <span aria-hidden="true">*</span>
            </label>
            <input
              id={nameInputId}
              type="text"
              required
              autoFocus
              disabled={submitting}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                if (error) setError(null);
              }}
              placeholder="e.g. Sahyadri Components Private Limited"
              aria-describedby={error ? errorId : undefined}
              className="vd-modal-input"
            />
          </div>

          <div className="vd-modal-actions">
            <button
              type="button"
              className="vd-secondary-btn"
              disabled={submitting}
              onClick={onClose}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="vd-btn-primary"
              disabled={submitting}
            >
              <span aria-hidden="true" className="vd-btn-gold-bar" />
              <span>{submitting ? "Creating..." : "Create client"}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

interface CreateMatterModalProps {
  eligibleFirms: FirmSummary[];
  initialFirmId?: string;
  onClose: () => void;
  onCreated: (matter: MatterDetail) => Promise<void> | void;
  onClientCreated?: (client: ClientSummary) => void;
}

export function CreateMatterModal({
  eligibleFirms,
  initialFirmId,
  onClose,
  onCreated,
  onClientCreated,
}: CreateMatterModalProps) {
  const id = useId();
  const [firmId, setFirmId] = useState(
    initialFirmId || eligibleFirms[0]?.id || "",
  );
  const [name, setName] = useState("");
  const [reference, setReference] = useState("");
  const [clientId, setClientId] = useState("");
  const [status, setStatus] = useState<"active" | "open">("active");
  const [description, setDescription] = useState("");

  const [clients, setClients] = useState<ClientSummary[]>([]);
  const [loadingClients, setLoadingClients] = useState(true);
  const [clientLoadError, setClientLoadError] = useState<string | null>(null);

  // Inline client creation (preserves all entered matter fields).
  const [showInlineClient, setShowInlineClient] = useState(false);
  const [inlineClientName, setInlineClientName] = useState("");
  const [creatingClient, setCreatingClient] = useState(false);
  const [inlineClientError, setInlineClientError] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const clientLoadGuardRef = useRef(createLatestRequestGuard());
  const mountedRef = useRef(true);
  const effectiveFirmId = firmId || eligibleFirms[0]?.id || "";

  useEffect(() => {
    mountedRef.current = true;
    const guard = clientLoadGuardRef.current;
    return () => {
      mountedRef.current = false;
      guard.cancel();
    };
  }, []);

  const loadClients = useCallback(async (targetFirmId: string) => {
    const token = clientLoadGuardRef.current.begin();
    if (!targetFirmId) {
      setClients([]);
      setLoadingClients(false);
      return;
    }
    setLoadingClients(true);
    setClientLoadError(null);
    try {
      const list = await api.listClients(targetFirmId);
      if (!mountedRef.current || !clientLoadGuardRef.current.isCurrent(token)) {
        return;
      }
      setClients(list);
      setClientId((prev) => {
        if (prev && list.some((c) => c.id === prev)) return prev;
        return list[0]?.id ?? "";
      });
      if (list.length === 0) {
        setShowInlineClient(true);
      }
    } catch (err) {
      if (!mountedRef.current || !clientLoadGuardRef.current.isCurrent(token)) {
        return;
      }
      setClientLoadError(
        err instanceof ApiError
          ? err.message
          : "Unable to load firm clients.",
      );
    } finally {
      if (mountedRef.current && clientLoadGuardRef.current.isCurrent(token)) {
        setLoadingClients(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadClients(effectiveFirmId);
    const guard = clientLoadGuardRef.current;
    return () => {
      guard.cancel();
    };
  }, [effectiveFirmId, loadClients]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !submitting && !creatingClient) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, submitting, creatingClient]);

  async function handleCreateInlineClient() {
    if (creatingClient) return;
    setInlineClientError(null);

    const validated = validateClientCreate({
      name: inlineClientName,
      firmId: effectiveFirmId,
    });
    if (!validated.ok) {
      setInlineClientError(validated.error);
      return;
    }

    const targetFirmAtStart = effectiveFirmId;
    setCreatingClient(true);
    try {
      const created = await api.createClient(validated.value);
      if (!mountedRef.current || targetFirmAtStart !== effectiveFirmId) {
        return;
      }
      setClients((prev) =>
        [...prev, created].sort((a, b) => a.name.localeCompare(b.name)),
      );
      setClientId(created.id);
      setInlineClientName("");
      setShowInlineClient(false);
      setClientLoadError(null);
      setError(null);
      onClientCreated?.(created);
    } catch (err) {
      if (!mountedRef.current) return;
      setInlineClientError(
        err instanceof ApiError
          ? err.message
          : "Unable to create client right now.",
      );
    } finally {
      if (mountedRef.current) {
        setCreatingClient(false);
      }
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || creatingClient) return;
    setError(null);

    const validated = validateMatterCreate({
      name,
      reference,
      clientId,
      description,
      status,
      firmId: eligibleFirms.length > 1 ? effectiveFirmId : undefined,
    });
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    setSubmitting(true);
    try {
      const created = await api.createMatter(validated.value);
      if (!mountedRef.current) return;
      await onCreated(created);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to create matter right now. Please try again.",
      );
      setSubmitting(false);
    }
  }

  const activeFirm =
    eligibleFirms.find((f) => f.id === effectiveFirmId) ?? eligibleFirms[0];
  const firmInputId = `${id}-firm`;
  const nameInputId = `${id}-name`;
  const refInputId = `${id}-ref`;
  const clientInputId = `${id}-client`;
  const inlineClientInputId = `${id}-inline-client`;
  const statusInputId = `${id}-status`;
  const descInputId = `${id}-description`;
  const errorId = `${id}-error`;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${id}-title`}
      onClick={(e) => {
        if (e.target === e.currentTarget && !submitting && !creatingClient) {
          onClose();
        }
      }}
    >
      <div className="modal-panel vd-modal-panel">
        <div className="modal-header vd-modal-header">
          <div>
            <p className="vd-eyebrow vd-eyebrow--compact">
              <span className="vd-eyebrow-rule" aria-hidden="true" />
              Matter register
            </p>
            <h2 id={`${id}-title`} className="vd-modal-title">
              Create legal matter
            </h2>
          </div>
          <button
            type="button"
            className="vd-secondary-btn"
            disabled={submitting || creatingClient}
            onClick={onClose}
          >
            Close
          </button>
        </div>

        <form onSubmit={handleSubmit} className="modal-body vd-modal-form" noValidate>
          {error && (
            <div id={errorId} className="alert-error" role="alert">
              {error}
            </div>
          )}

          {eligibleFirms.length > 1 ? (
            <div className="vd-modal-field">
              <label htmlFor={firmInputId} className="vd-modal-label">
                Firm workspace
              </label>
              <select
                id={firmInputId}
                className="vd-modal-input"
                value={effectiveFirmId}
                disabled={submitting || creatingClient}
                onChange={(e) => {
                  setFirmId(e.target.value);
                  setClientId("");
                  setShowInlineClient(false);
                }}
              >
                {eligibleFirms.map((firm) => (
                  <option key={firm.id} value={firm.id}>
                    {firm.name} ({formatLabel(firm.role)})
                  </option>
                ))}
              </select>
            </div>
          ) : activeFirm ? (
            <div className="vd-modal-meta">
              Firm workspace: <strong>{activeFirm.name}</strong> &middot; Your role:{" "}
              <strong>{formatLabel(activeFirm.role)}</strong>
            </div>
          ) : null}

          <div className="vd-modal-row">
            <div className="vd-modal-field">
              <label htmlFor={nameInputId} className="vd-modal-label">
                Matter name <span aria-hidden="true">*</span>
              </label>
              <input
                id={nameInputId}
                type="text"
                required
                autoFocus
                disabled={submitting}
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (error) setError(null);
                }}
                placeholder="e.g. Sahyadri Supply Agreement Review"
                aria-describedby={error ? errorId : undefined}
                className="vd-modal-input"
              />
            </div>

            <div className="vd-modal-field">
              <label htmlFor={refInputId} className="vd-modal-label">
                Matter reference
              </label>
              <input
                id={refInputId}
                type="text"
                disabled={submitting}
                value={reference}
                onChange={(e) => {
                  setReference(e.target.value);
                  if (error) setError(null);
                }}
                placeholder="Auto-generated if blank (e.g. MTR-2026-001)"
                className="vd-modal-input"
              />
            </div>
          </div>

          <div className="vd-modal-row">
            <div className="vd-modal-field">
              <div className="vd-modal-label-row">
                <label htmlFor={clientInputId} className="vd-modal-label">
                  Client <span aria-hidden="true">*</span>
                </label>
                <button
                  type="button"
                  className="vd-link-btn"
                  disabled={submitting || creatingClient}
                  onClick={() => {
                    setShowInlineClient((prev) => !prev);
                    setInlineClientError(null);
                  }}
                >
                  {showInlineClient ? "Hide new client" : "+ New client"}
                </button>
              </div>
              {loadingClients ? (
                <div className="vd-modal-hint" role="status">
                  Loading firm clients...
                </div>
              ) : clientLoadError ? (
                <div className="alert-error" role="alert">
                  <span>{clientLoadError}</span>{" "}
                  <button
                    type="button"
                    className="vd-link-btn"
                    onClick={() => void loadClients(effectiveFirmId)}
                  >
                    Retry
                  </button>
                </div>
              ) : (
                <select
                  id={clientInputId}
                  className="vd-modal-input"
                  value={clientId}
                  disabled={submitting || clients.length === 0}
                  onChange={(e) => {
                    setClientId(e.target.value);
                    if (error) setError(null);
                  }}
                >
                  {clients.length === 0 ? (
                    <option value="">No clients yet — create one below</option>
                  ) : (
                    clients.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))
                  )}
                </select>
              )}
            </div>

            <div className="vd-modal-field">
              <label htmlFor={statusInputId} className="vd-modal-label">
                Initial status
              </label>
              <select
                id={statusInputId}
                className="vd-modal-input"
                value={status}
                disabled={submitting}
                onChange={(e) =>
                  setStatus(e.target.value === "open" ? "open" : "active")
                }
              >
                <option value="active">Active</option>
                <option value="open">Open</option>
              </select>
            </div>
          </div>

          {showInlineClient && (
            <div className="vd-inline-client-box">
              <p className="vd-inline-client-title">
                Create client without losing matter details
              </p>
              {inlineClientError && (
                <div className="alert-error" role="alert" style={{ marginBottom: "0.6rem" }}>
                  {inlineClientError}
                </div>
              )}
              <div className="vd-inline-client-row">
                <label htmlFor={inlineClientInputId} className="sr-only">
                  New client name
                </label>
                <input
                  id={inlineClientInputId}
                  type="text"
                  disabled={creatingClient || submitting}
                  value={inlineClientName}
                  onChange={(e) => {
                    setInlineClientName(e.target.value);
                    if (inlineClientError) setInlineClientError(null);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void handleCreateInlineClient();
                    }
                  }}
                  placeholder="New client name"
                  className="vd-modal-input"
                />
                <button
                  type="button"
                  className="vd-secondary-btn"
                  disabled={creatingClient || submitting}
                  onClick={() => void handleCreateInlineClient()}
                >
                  {creatingClient ? "Adding..." : "Save client"}
                </button>
              </div>
            </div>
          )}

          <div className="vd-modal-field">
            <label htmlFor={descInputId} className="vd-modal-label">
              Description
            </label>
            <textarea
              id={descInputId}
              rows={3}
              disabled={submitting}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional scope, commercial background, or instructions..."
              className="vd-modal-input vd-modal-textarea"
            />
          </div>

          <div className="vd-modal-actions">
            <button
              type="button"
              className="vd-secondary-btn"
              disabled={submitting || creatingClient}
              onClick={onClose}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="vd-btn-primary"
              disabled={submitting || creatingClient || loadingClients}
            >
              <span aria-hidden="true" className="vd-btn-gold-bar" />
              <span>{submitting ? "Creating matter..." : "Create matter"}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
