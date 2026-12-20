"use client";

import Link from "next/link";
import { FormEvent, useId, useState } from "react";
import { LegalWorkspaceScene } from "@/components/LegalWorkspaceScene";
import { VaidhMark } from "@/components/VaidhMark";
import {
  PASSWORD_RESET_MIN_LENGTH,
  validatePasswordResetConfirm,
} from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";

export default function ResetPasswordPage() {
  const id = useId();
  const [token, setToken] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (submitting) return;
    setError(null);

    const validated = validatePasswordResetConfirm({
      token,
      newPassword,
      confirmPassword,
    });
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    setSubmitting(true);
    try {
      const resp = await api.confirmPasswordReset(
        validated.value.token,
        validated.value.newPassword,
      );
      setToken("");
      setNewPassword("");
      setConfirmPassword("");
      setSuccessMessage(
        resp.message || "Password updated and existing sessions revoked.",
      );
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to reset password right now.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const tokenId = `${id}-token`;
  const passwordId = `${id}-new-password`;
  const confirmId = `${id}-confirm-password`;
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
              Set a new <em>password.</em>
            </p>
          </div>
        </div>

        <div className="vl-panel-slot">
          <div className="vl-panel-float vl-panel-stack">
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--back" />
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--mid" />

            <section aria-labelledby="reset-heading" className="vl-paper-grain vl-panel">
              <p className="vl-eyebrow vl-eyebrow--gold-deep">
                <span className="vl-eyebrow-rule" aria-hidden="true" />
                Password reset
              </p>
              <h1 id="reset-heading" className="vl-panel-title">
                Confirm new password<span className="vl-panel-title-dot">.</span>
              </h1>

              {successMessage ? (
                <div className="alert-success" role="status" style={{ marginTop: "1rem" }}>
                  <p>{successMessage}</p>
                  <p style={{ marginTop: "0.5rem" }}>
                    <Link href="/login">Continue to sign in</Link>
                  </p>
                </div>
              ) : null}

              {error ? (
                <div id={errorId} className="alert-error" role="alert" style={{ marginTop: "1rem" }}>
                  {error}
                </div>
              ) : null}

              <form onSubmit={handleSubmit} aria-busy={submitting} className="vl-form">
                <div>
                  <label htmlFor={tokenId} className="vl-label">
                    Reset token
                  </label>
                  <div className="vl-field">
                    <input
                      id={tokenId}
                      name="token"
                      type="password"
                      autoComplete="off"
                      required
                      disabled={submitting}
                      value={token}
                      onChange={(e) => {
                        setToken(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Paste single-use reset token"
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input"
                    />
                  </div>
                </div>

                <div className="vl-field-group">
                  <label htmlFor={passwordId} className="vl-label">
                    New password (min {PASSWORD_RESET_MIN_LENGTH} characters)
                  </label>
                  <div className="vl-field">
                    <input
                      id={passwordId}
                      name="new_password"
                      type="password"
                      autoComplete="new-password"
                      minLength={PASSWORD_RESET_MIN_LENGTH}
                      required
                      disabled={submitting}
                      value={newPassword}
                      onChange={(e) => {
                        setNewPassword(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Enter new password"
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input"
                    />
                  </div>
                </div>

                <div className="vl-field-group">
                  <label htmlFor={confirmId} className="vl-label">
                    Confirm new password
                  </label>
                  <div className="vl-field">
                    <input
                      id={confirmId}
                      name="confirm_password"
                      type="password"
                      autoComplete="new-password"
                      minLength={PASSWORD_RESET_MIN_LENGTH}
                      required
                      disabled={submitting}
                      value={confirmPassword}
                      onChange={(e) => {
                        setConfirmPassword(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Re-enter new password"
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input"
                    />
                  </div>
                </div>

                <div className="vl-submit-wrap">
                  <button type="submit" disabled={submitting} className="vl-submit">
                    <span aria-hidden="true" className="vl-submit-bar" />
                    <span aria-live="polite">
                      {submitting ? "Updating password" : "Update password"}
                    </span>
                  </button>
                </div>

                <p className="muted-sm" style={{ marginTop: "1rem", display: "flex", gap: "1rem", flexWrap: "wrap" }}>
                  <Link href="/forgot-password">Request a reset</Link>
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
