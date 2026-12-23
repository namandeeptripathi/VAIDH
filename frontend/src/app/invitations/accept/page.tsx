"use client";

import Link from "next/link";
import { FormEvent, useEffect, useId, useState } from "react";
import { DashboardSidebar } from "@/components/DashboardSidebar";
import { StatusPanel } from "@/components/StatusPanel";
import { VaidhMark } from "@/components/VaidhMark";
import {
  formatInvitationAcceptError,
  validateInvitationAccept,
} from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";
import { formatLabel } from "@/lib/format";
import type { InvitationAcceptResponse, UserSummary } from "@/lib/types";

export default function AcceptInvitationPage() {
  const id = useId();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [unauthenticated, setUnauthenticated] = useState(false);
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
          setUnauthenticated(true);
          return;
        }
        setError(
          err instanceof ApiError ? err.message : "Unable to verify current session.",
        );
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, []);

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
      try {
        const refreshed = await api.me();
        setUser(refreshed);
      } catch {
        // Non-critical: acceptance succeeded even if sidebar refresh fails.
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? formatInvitationAcceptError(err.status, err.message)
          : "Unable to accept invitation.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSwitchAccount() {
    setSubmitting(true);
    try {
      await api.logout();
    } catch {
      // Proceed to login even if cookie was already cleared.
    }
    window.location.assign("/login?next=/invitations/accept");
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
            {user ? (
              <Link
                href={user.firms.length > 0 ? "/matters" : "/onboarding"}
                className="btn btn-secondary btn-sm"
              >
                {user.firms.length > 0 ? "Back to Matters" : "Back to Onboarding"}
              </Link>
            ) : (
              <Link href="/login?next=/invitations/accept" className="btn btn-secondary btn-sm">
                Sign in
              </Link>
            )}
          </div>
        </header>

        <main className="vd-main">
          <div className="vd-container">
            {loading ? (
              <StatusPanel
                title="Verifying session"
                message="Checking your authenticated workspace session..."
              />
            ) : unauthenticated ? (
              <section className="panel ws-panel" aria-labelledby="accept-invite-heading" style={{ maxWidth: "600px" }}>
                <div className="ws-panel-header">
                  <div>
                    <h2 id="accept-invite-heading" className="ws-panel-title">
                      Sign in or Register to Accept
                    </h2>
                    <p className="ws-panel-subtitle">
                      Invitation tokens are bound to the exact invited email address and can only
                      be redeemed after authenticating.
                    </p>
                  </div>
                </div>
                <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", marginTop: "1rem" }}>
                  <Link href="/login?next=/invitations/accept" className="btn btn-primary btn-sm">
                    Sign in to accept
                  </Link>
                  <Link href="/register?next=/invitations/accept" className="btn btn-secondary btn-sm">
                    Create account with invited email
                  </Link>
                </div>
                <p className="muted-sm" style={{ marginTop: "0.85rem" }}>
                  If you do not yet have a VAIDH account, register using the exact email address
                  that received the invitation. You will return directly to this page after signing in.
                </p>
              </section>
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

                {user && user.firms.length === 0 && !accepted ? (
                  <p className="muted-sm" style={{ marginTop: "0.75rem" }}>
                    Your account does not belong to a firm yet. Accepting a valid invitation will
                    grant access to the inviting firm and matter with your assigned role.
                  </p>
                ) : null}

                {accepted ? (
                  <div className="alert-success ws-alert" role="status" style={{ marginTop: "1rem" }}>
                    <p>
                      Invitation accepted. You now have{" "}
                      <strong>{formatLabel(accepted.role)}</strong> access to{" "}
                      <strong>{accepted.matter_name ?? accepted.matter_id}</strong>
                      {accepted.firm_name ? (
                        <>
                          {" "}
                          at <strong>{accepted.firm_name}</strong>
                        </>
                      ) : null}
                      .
                    </p>
                    <p className="muted-sm" style={{ marginTop: "0.35rem" }}>
                      Firm: <code>{accepted.firm_id}</code> · Matter:{" "}
                      <code>{accepted.matter_id}</code>
                    </p>
                    <div style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap", marginTop: "0.75rem" }}>
                      <Link
                        href={`/matters/${encodeURIComponent(accepted.matter_id)}`}
                        className="btn btn-primary btn-sm"
                      >
                        Open matter
                      </Link>
                      <Link href="/dashboard" className="btn btn-secondary btn-sm">
                        Go to dashboard
                      </Link>
                    </div>
                  </div>
                ) : null}

                {error ? (
                  <div id={errorId} className="alert-error ws-alert" role="alert" style={{ marginTop: "1rem" }}>
                    {error}
                  </div>
                ) : null}

                {!accepted ? (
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
                    <div style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap" }}>
                      <button
                        type="submit"
                        className="btn btn-primary btn-sm"
                        disabled={submitting}
                      >
                        {submitting ? "Accepting..." : "Accept invitation"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={submitting}
                        onClick={() => void handleSwitchAccount()}
                      >
                        Use a different account
                      </button>
                    </div>
                  </form>
                ) : null}
              </section>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
