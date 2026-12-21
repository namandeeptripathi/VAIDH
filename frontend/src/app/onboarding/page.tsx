"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { LegalWorkspaceScene } from "@/components/LegalWorkspaceScene";
import { VaidhMark } from "@/components/VaidhMark";
import { userNeedsOnboarding, validateWorkspaceCreate } from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";
import { dispatchVaidhLogoutEvent } from "@/lib/realtime";
import type { UserSummary } from "@/lib/types";

export default function OnboardingPage() {
  const id = useId();
  const router = useRouter();
  const busyRef = useRef(false);

  const [user, setUser] = useState<UserSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [workspaceName, setWorkspaceName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function verifySession() {
      try {
        const currentUser = await api.me();
        if (!active) return;
        if (!userNeedsOnboarding(currentUser)) {
          router.replace("/dashboard");
          return;
        }
        setUser(currentUser);
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to verify your session right now.",
        );
      } finally {
        if (active) setLoading(false);
      }
    }
    verifySession();
    return () => {
      active = false;
    };
  }, [router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busyRef.current) return;
    setError(null);

    const validated = validateWorkspaceCreate({ name: workspaceName });
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    busyRef.current = true;
    setSubmitting(true);
    try {
      await api.createWorkspace(validated.value);
      router.replace("/dashboard");
    } catch (err) {
      busyRef.current = false;
      setSubmitting(false);
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
        return;
      }
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to create workspace right now. Please try again.",
      );
    }
  }

  async function handleSignOut() {
    if (signingOut) return;
    setSigningOut(true);
    dispatchVaidhLogoutEvent();
    try {
      await api.logout();
    } finally {
      router.replace("/login");
    }
  }

  const nameId = `${id}-workspace-name`;
  const errorId = `${id}-error`;

  return (
    <main className="vaidh-login">
      <LegalWorkspaceScene />

      <div className="vl-layout">
        <div className="vl-hero">
          <div className="vl-brand">
            <VaidhMark tone="dark" className="vl-brand-mark" />
            <span className="vl-brand-wordmark">VAIDH</span>
          </div>
          <div className="vl-hero-copy">
            <p className="vl-eyebrow vl-eyebrow--gold">
              <span className="vl-eyebrow-rule" aria-hidden="true" />
              First-time setup
            </p>
            <p className="vl-headline">
              Set up your <em>firm workspace.</em>
            </p>
          </div>
        </div>

        <div className="vl-panel-slot">
          <div className="vl-panel-float vl-panel-stack">
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--back" />
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--mid" />

            <section aria-labelledby="onboarding-heading" className="vl-paper-grain vl-panel">
              <p className="vl-eyebrow vl-eyebrow--gold-deep">
                <span className="vl-eyebrow-rule" aria-hidden="true" />
                Workspace onboarding
              </p>
              <h1 id="onboarding-heading" className="vl-panel-title">
                Create your workspace<span className="vl-panel-title-dot">.</span>
              </h1>

              {loading ? (
                <p className="muted-sm" role="status" style={{ marginTop: "1rem" }}>
                  Preparing your onboarding...
                </p>
              ) : (
                <>
                  {user ? (
                    <p className="muted-sm" style={{ marginTop: "0.5rem" }}>
                      Signed in as <strong>{user.full_name}</strong> ({user.email}). Name your
                      firm or practice to create an isolated workspace where you are the initial
                      Partner administrator.
                    </p>
                  ) : null}

                  {error ? (
                    <div id={errorId} className="alert-error" role="alert" style={{ marginTop: "1rem" }}>
                      {error}
                    </div>
                  ) : null}

                  <form
                    onSubmit={handleSubmit}
                    aria-busy={submitting}
                    noValidate
                    className="vl-form"
                  >
                    <div>
                      <label htmlFor={nameId} className="vl-label">
                        Workspace / firm name
                      </label>
                      <div className="vl-field">
                        <input
                          id={nameId}
                          name="workspace_name"
                          type="text"
                          required
                          autoFocus
                          disabled={submitting}
                          value={workspaceName}
                          onChange={(e) => {
                            setWorkspaceName(e.target.value);
                            if (error) setError(null);
                          }}
                          placeholder="e.g. Sharma & Associates"
                          aria-describedby={error ? errorId : undefined}
                          className="vl-input"
                        />
                      </div>
                    </div>

                    <div className="vl-submit-wrap">
                      <button
                        type="submit"
                        disabled={submitting}
                        className="vl-submit"
                      >
                        <span aria-hidden="true" className="vl-submit-bar" />
                        {submitting ? (
                          <span aria-hidden="true" className="vl-submit-progress" />
                        ) : null}
                        <span aria-live="polite">
                          {submitting ? "Creating workspace" : "Create workspace"}
                        </span>
                        {submitting ? (
                          <svg
                            viewBox="0 0 24 24"
                            fill="none"
                            aria-hidden="true"
                            className="vl-submit-icon vl-spin"
                          >
                            <path
                              d="M21 12a9 9 0 11-6.219-8.56"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                            />
                          </svg>
                        ) : (
                          <svg
                            viewBox="0 0 24 24"
                            fill="none"
                            aria-hidden="true"
                            className="vl-submit-icon vl-submit-arrow"
                          >
                            <path
                              d="M5 12h14M13 6l6 6-6 6"
                              stroke="currentColor"
                              strokeWidth="1.9"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            />
                          </svg>
                        )}
                      </button>
                    </div>

                    <p
                      className="muted-sm"
                      style={{
                        marginTop: "1rem",
                        display: "flex",
                        justifyContent: "space-between",
                        gap: "0.75rem",
                        flexWrap: "wrap",
                      }}
                    >
                      <Link href="/invitations/accept">Have an invitation token?</Link>
                      <button
                        type="button"
                        onClick={handleSignOut}
                        disabled={signingOut}
                        style={{
                          background: "none",
                          border: "none",
                          padding: 0,
                          color: "inherit",
                          textDecoration: "underline",
                          cursor: "pointer",
                          font: "inherit",
                        }}
                      >
                        {signingOut ? "Signing out..." : "Sign out"}
                      </button>
                    </p>
                  </form>
                </>
              )}
            </section>
          </div>
        </div>
      </div>
    </main>
  );
}
