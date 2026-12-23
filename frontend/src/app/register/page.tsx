"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { LegalWorkspaceScene } from "@/components/LegalWorkspaceScene";
import { VaidhMark } from "@/components/VaidhMark";
import {
  PASSWORD_MIN_LENGTH,
  resolveSafePostAuthPath,
  validateRegistration,
} from "@/lib/accountFlows";
import { ApiError, api } from "@/lib/api";

export default function RegisterPage() {
  const id = useId();
  const router = useRouter();
  const busyRef = useRef(false);

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nextPath, setNextPath] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const requestedNext = new URLSearchParams(window.location.search).get("next");
      setNextPath(resolveSafePostAuthPath(requestedNext));
    }
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busyRef.current) return;
    setError(null);

    const validated = validateRegistration({
      fullName,
      email,
      password,
      confirmPassword,
    });
    if (!validated.ok) {
      setError(validated.error);
      return;
    }

    busyRef.current = true;
    setSubmitting(true);
    try {
      await api.register(validated.value);
      router.replace(nextPath === "/invitations/accept" ? "/invitations/accept" : "/onboarding");
    } catch (err) {
      busyRef.current = false;
      setSubmitting(false);
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to reach the VAIDH backend. Check that the API server is running.",
      );
    }
  }

  const nameId = `${id}-name`;
  const emailId = `${id}-email`;
  const passwordId = `${id}-password`;
  const confirmId = `${id}-confirm`;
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
              New workspace
            </p>
            <p className="vl-headline">
              Begin with a <em>private, ordered</em> foundation.
            </p>
          </div>
        </div>

        <div className="vl-panel-slot">
          <div className="vl-panel-float vl-panel-stack">
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--back" />
            <div aria-hidden="true" className="vl-paper-grain vl-sheet vl-sheet--mid" />

            <section aria-labelledby="register-heading" className="vl-paper-grain vl-panel">
              <p className="vl-eyebrow vl-eyebrow--gold-deep">
                <span className="vl-eyebrow-rule" aria-hidden="true" />
                Registration
              </p>
              <h1 id="register-heading" className="vl-panel-title">
                Create your account<span className="vl-panel-title-dot">.</span>
              </h1>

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
                    Full name
                  </label>
                  <div className="vl-field">
                    <input
                      id={nameId}
                      name="full_name"
                      type="text"
                      autoComplete="name"
                      required
                      disabled={submitting}
                      value={fullName}
                      onChange={(e) => {
                        setFullName(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Your full name"
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input"
                    />
                  </div>
                </div>

                <div className="vl-field-group">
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

                <div className="vl-field-group">
                  <label htmlFor={passwordId} className="vl-label">
                    Password
                  </label>
                  <div className="vl-field vl-field--password">
                    <input
                      id={passwordId}
                      name="password"
                      type={showPassword ? "text" : "password"}
                      autoComplete="new-password"
                      required
                      minLength={PASSWORD_MIN_LENGTH}
                      disabled={submitting}
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder={`At least ${PASSWORD_MIN_LENGTH} characters (letter + number)`}
                      aria-describedby={error ? errorId : undefined}
                      className="vl-input vl-input--password"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((prev) => !prev)}
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      aria-pressed={showPassword}
                      className="vl-eye-btn"
                    >
                      <span className="vl-eye-stack" aria-hidden="true">
                        <svg
                          viewBox="0 0 24 24"
                          fill="none"
                          className={`vl-eye-icon${showPassword ? " is-hidden" : " is-visible"}`}
                        >
                          <path
                            d="M1.5 12C2.95 8.49 6.82 4.86 12 4.86s9.05 3.63 10.5 7.14c-1.45 3.51-5.32 7.14-10.5 7.14S2.95 15.51 1.5 12z"
                            stroke="currentColor"
                            strokeWidth="1.75"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                          <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.75" />
                        </svg>
                        <svg
                          viewBox="0 0 24 24"
                          fill="none"
                          className={`vl-eye-icon${showPassword ? " is-visible" : " is-hidden"}`}
                        >
                          <path
                            d="M3 3l18 18M10.58 10.58A2 2 0 0013.42 13.42"
                            stroke="currentColor"
                            strokeWidth="1.75"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                          <path
                            d="M9.88 5.09A9.77 9.77 0 0112 4.86c5.18 0 9.05 3.63 10.5 7.14a11.35 11.35 0 01-3.17 4.44M6.61 6.61A11.4 11.4 0 001.5 12c1.45 3.51 5.32 7.14 10.5 7.14 1.66 0 3.2-.37 4.58-1.02"
                            stroke="currentColor"
                            strokeWidth="1.75"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      </span>
                    </button>
                  </div>
                </div>

                <div className="vl-field-group">
                  <label htmlFor={confirmId} className="vl-label">
                    Confirm password
                  </label>
                  <div className="vl-field">
                    <input
                      id={confirmId}
                      name="password_confirm"
                      type={showPassword ? "text" : "password"}
                      autoComplete="new-password"
                      required
                      disabled={submitting}
                      value={confirmPassword}
                      onChange={(e) => {
                        setConfirmPassword(e.target.value);
                        if (error) setError(null);
                      }}
                      placeholder="Re-enter your password"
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
                      {submitting ? "Creating account" : "Create account"}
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

                <p className="muted-sm" style={{ marginTop: "1rem", textAlign: "center" }}>
                  Already have an account?{" "}
                  <Link href={nextPath ? `/login?next=${encodeURIComponent(nextPath)}` : "/login"}>
                    Sign in
                  </Link>
                </p>
              </form>
            </section>
          </div>
        </div>
      </div>
    </main>
  );
}
