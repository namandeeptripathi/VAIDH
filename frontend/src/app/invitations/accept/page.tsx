"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useId, useState } from "react";
import { DashboardSidebar } from "@/components/DashboardSidebar";
import { StatusPanel } from "@/components/StatusPanel";
import { VaidhMark } from "@/components/VaidhMark";
import { validateInvitationAccept } from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";
import { formatLabel } from "@/lib/format";
import type { InvitationAcceptResponse, UserSummary } from "@/lib/types";

export default function AcceptInvitationPage() {
  const id = useId();
  const router = useRouter();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [accepted, setAccepted] = useState<InvitationAcceptResponse | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const currentUser = await api.me();
        if (!active) return;
        setUser(currentUser);
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof ApiError ? err.message : "Unable to verify current session.",
        );
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => {
      active = false;
    };
  }, [router]);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (submitting) return;
    setError(null);
    setAccepted(null);

    const validated = validateInvitationAccept(token);
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    setSubmitting(true);
    try {
      const resp = await api.acceptInvitation(validated.value.token);
      setToken("");
      setAccepted(resp);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Unable to accept invitation.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const tokenId = `${id}-token`;
  const errorId = `${id}-error`;

  return (
    <div className={`vaidh-dash vd-layout${!user ? " vd-layout--state" : ""}`}>
      {user ? (
        <DashboardSidebar
          user={user}
          context={{ kind: "global" }}
          mobileOpen={sidebarOpen}
          onCloseMobile={() => setSidebarOpen(false)}
        />
      ) : (
        <div className="vd-sidebar-placeholder" aria-hidden="true">
          <div className="vd-sidebar-placeholder-brand">
            <VaidhMark tone="dark" className="vd-sidebar-mark" />
            <span className="vd-sidebar-wordmark">VAIDH</span>
          </div>
        </div>
      )}

      <div className="vd-content-area">
        <header className="vd-topbar">
          <div className="vd-topbar-left">
            <h1 className="vd-topbar-title">Accept Invitation</h1>
          </div>
          <div className="vd-topbar-right">
            <Link href="/matters" className="btn btn-secondary btn-sm">
              Back to Matters
            </Link>
          </div>
        </header>

        <main className="vd-main">
          <div className="vd-container">
            {loading ? (
              <StatusPanel
                title="Verifying session"
                message="Checking your authenticated workspace session..."
              />
            ) : (
              <section className="panel ws-panel" aria-labelledby="accept-invite-heading" style={{ maxWidth: "600px" }}>
                <div className="ws-panel-header">
                  <div>
                    <h2 id="accept-invite-heading" className="ws-panel-title">
                      Join a Matter Workspace
                    </h2>
                    <p className="ws-panel-subtitle">
                      Paste the single-use invitation token issued for{" "}
                      <strong>{user?.email}</strong>. Invitations must match your signed-in email
                      and can only be used once.
                    </p>
                  </div>
                </div>

                {accepted ? (
                  <div className="alert-success ws-alert" role="status">
                    <p>
                      Invitation accepted. You now have{" "}
                      <strong>{formatLabel(accepted.role)}</strong> access to matter{" "}
                      <strong>{accepted.matter_id}</strong>.
                    </p>
                    <p style={{ marginTop: "0.5rem" }}>
                      <Link
                        href={`/matters/${encodeURIComponent(accepted.matter_id)}`}
                        className="btn btn-primary btn-sm"
                      >
                        Open matter
                      </Link>
                    </p>
                  </div>
                ) : null}

                {error ? (
                  <div id={errorId} className="alert-error ws-alert" role="alert">
                    {error}
                  </div>
                ) : null}

                <form onSubmit={handleSubmit} aria-busy={submitting} style={{ marginTop: "1rem" }}>
                  <label htmlFor={tokenId} className="muted-sm" style={{ display: "block", marginBottom: "0.35rem" }}>
                    Invitation token
                  </label>
                  <input
                    id={tokenId}
                    type="password"
                    autoComplete="off"
                    required
                    disabled={submitting}
                    value={token}
                    onChange={(e) => {
                      setToken(e.target.value);
                      if (error) setError(null);
                    }}
                    placeholder="Paste single-use invitation token"
                    aria-describedby={error ? errorId : undefined}
                    className="ws-input"
                    style={{ width: "100%", marginBottom: "0.75rem" }}
                  />
                  <button
                    type="submit"
                    className="btn btn-primary btn-sm"
                    disabled={submitting}
                  >
                    {submitting ? "Accepting..." : "Accept invitation"}
                  </button>
                </form>
              </section>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
