"use client";

import Link from "next/link";
import { FormEvent, useId, useState } from "react";
import { LegalWorkspaceScene } from "@/components/LegalWorkspaceScene";
import { VaidhMark } from "@/components/VaidhMark";
import {
  NON_ENUMERATING_RESET_MESSAGE,
  validatePasswordResetRequest,
} from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";

export default function ForgotPasswordPage() {
  const id = useId();
  const [email, setEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submittedMessage, setSubmittedMessage] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (submitting) return;
    setError(null);

    const validated = validatePasswordResetRequest(email);
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    setSubmitting(true);
    try {
      const resp = await api.requestPasswordReset(validated.value.email);
      setSubmittedMessage(resp.message || NON_ENUMERATING_RESET_MESSAGE);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to submit password reset request right now.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const emailId = `${id}-email`;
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
              Account recovery
            </p>
            <p className="vl-headline">
              Secure access, <em>restored safely.</em>
            </p>
          </div>
        </div>

        <div className="vl-panel-slot">
          <div className="vl-panel-float vl-panel-stack">
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--back" />
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--mid" />

            <section aria-labelledby="forgot-heading" className="vl-paper-grain vl-panel">
              <p className="vl-eyebrow vl-eyebrow--gold-deep">
                <span className="vl-eyebrow-rule" aria-hidden="true" />
                Password reset
              </p>
              <h1 id="forgot-heading" className="vl-panel-title">
                Request a reset<span className="vl-panel-title-dot">.</span>
              </h1>

              <p className="muted-sm" style={{ marginTop: "0.5rem" }}>
                Note: This backend does not include automated email delivery. Requests are
                accepted securely and never reveal whether an account exists, but an operator
                must integrate out-of-band delivery before end-to-end email reset is operational.
              </p>

              {submittedMessage ? (
                <div className="alert-success" role="status" style={{ marginTop: "1rem" }}>
                  <p>{submittedMessage}</p>
                </div>
              ) : null}

              {error ? (
                <div id={errorId} className="alert-error" role="alert" style={{ marginTop: "1rem" }}>
                  {error}
                </div>
              ) : null}

              <form onSubmit={handleSubmit} aria-busy={submitting} className="vl-form">
                <div>
                  <label htmlFor={emailId} className="vl-label">
                    Work email
                  </label>
                  <div className="vl-field">
                    <input
                      id={emailId}
                      name="email"
                      type="email"
                      autoComplete="email"
                      inputMode="email"
                      required
                      disabled={submitting}
                      value={email}
                      onChange={(e) => {
                        setEmail(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="name@firm.example"
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input"
                    />
                  </div>
                </div>

                <div className="vl-submit-wrap">
                  <button type="submit" disabled={submitting} className="vl-submit">
                    <span aria-hidden="true" className="vl-submit-bar" />
                    <span aria-live="polite">
                      {submitting ? "Submitting request" : "Request reset"}
                    </span>
                  </button>
                </div>

                <p className="muted-sm" style={{ marginTop: "1rem", display: "flex", gap: "1rem", flexWrap: "wrap" }}>
                  <Link href="/reset-password">Have a reset token?</Link>
                  <Link href="/login">Back to sign in</Link>
                </p>
              </form>
            </section>
          </div>
        </div>
      </div>
    </main>
  );
}
