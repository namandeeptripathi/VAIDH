"use client";

import {
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { LegalWorkspaceScene } from "@/components/LegalWorkspaceScene";
import { VaidhMark } from "@/components/VaidhMark";
import { getPostAuthRoute, resolveSafePostAuthPath } from "@/lib/accountFlows";
import { formatLabel } from "@/lib/format";
import { ApiError, api } from "@/lib/api";
import type { DemoAccountInfo } from "@/lib/types";

/**
 * Post-authentication transition sequence:
 * form -> leaving (panel lifts away) -> welcome -> handoff (fade to navy) -> /dashboard.
 */
type Phase = "form" | "leaving" | "welcome" | "handoff";

const TIMING = {
  full: { leaving: 850, welcome: 2700, handoff: 700 },
  reduced: { leaving: 0, welcome: 1800, handoff: 0 },
} as const;

const cssVars = (vars: Record<string, string | number>) => vars as CSSProperties;

function FieldMessage({ id, message }: { id: string; message: string | null }) {
  const [shown, setShown] = useState<string | null>(message);

  useEffect(() => {
    if (message) {
      setShown(message);
    }
  }, [message]);

  return (
    <div className="vl-msg" data-open={Boolean(message)} aria-hidden={!message}>
      <div>
        <p id={id} role={message ? "alert" : undefined} className="vl-msg-text">
          {message ?? shown}
        </p>
      </div>
    </div>
  );
}

function WelcomeOverlay({ name, leaving }: { name: string; leaving: boolean }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={`vl-welcome${leaving ? " vl-welcome-out" : ""}`}
    >
      <div className="vl-welcome-line" style={cssVars({ "--d": "0.05s" })}>
        <VaidhMark tone="dark" className="vl-welcome-mark" />
      </div>
      <p className="vl-welcome-kicker vl-welcome-line" style={cssVars({ "--d": "0.2s" })}>
        Welcome back,
      </p>
      <p className="vl-welcome-name vl-welcome-line" style={cssVars({ "--d": "0.4s" })}>
        {name}
      </p>
      <span
        aria-hidden="true"
        className="vl-welcome-rule"
        style={cssVars({ "--d": "0.75s" })}
      />
      <p className="vl-welcome-sub vl-welcome-line" style={cssVars({ "--d": "1s" })}>
        Your workspace is ready.
      </p>
    </div>
  );
}

export default function LoginPage() {
  const router = useRouter();
  const id = useId();
  const rootRef = useRef<HTMLElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const timersRef = useRef<number[]>([]);
  const busyRef = useRef(false);
  const aliveRef = useRef(true);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<"idle" | "submitting" | "success">("idle");
  const [phase, setPhase] = useState<Phase>("form");
  const [authenticatedName, setAuthenticatedName] = useState("");
  const [demoAccounts, setDemoAccounts] = useState<DemoAccountInfo[]>([]);
  const [nextPath, setNextPath] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const requestedNext = new URLSearchParams(window.location.search).get("next");
      setNextPath(resolveSafePostAuthPath(requestedNext));
    }
  }, []);

  useEffect(() => {
    let active = true;
    api
      .demoStatus()
      .then((res) => {
        if (active && res.demo_mode_enabled && res.accounts.length > 0) {
          setDemoAccounts(res.accounts);
        }
      })
      .catch(() => {
        // Non-critical: silently omit demo directory if unavailable.
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    aliveRef.current = true;
    const pendingTimers = timersRef.current;

    return () => {
      aliveRef.current = false;
      pendingTimers.forEach((timerId) => window.clearTimeout(timerId));
      pendingTimers.length = 0;
    };
  }, []);

  // Gentle pointer-driven parallax shared by scene layers and the floating panel.
  useEffect(() => {
    const root = rootRef.current;
    if (!root || typeof window === "undefined") {
      return;
    }

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const finePointer = window.matchMedia("(pointer: fine)");
    if (reducedMotion.matches || !finePointer.matches) {
      root.style.setProperty("--px", "0");
      root.style.setProperty("--py", "0");
      return;
    }

    let frameId = 0;
    const handlePointerMove = (event: PointerEvent) => {
      if (reducedMotion.matches) {
        return;
      }
      window.cancelAnimationFrame(frameId);
      frameId = window.requestAnimationFrame(() => {
        const px = (event.clientX / window.innerWidth) * 2 - 1;
        const py = (event.clientY / window.innerHeight) * 2 - 1;
        root.style.setProperty("--px", px.toFixed(3));
        root.style.setProperty("--py", py.toFixed(3));
      });
    };

    const handlePointerLeave = () => {
      window.cancelAnimationFrame(frameId);
      root.style.setProperty("--px", "0");
      root.style.setProperty("--py", "0");
    };

    window.addEventListener("pointermove", handlePointerMove, { passive: true });
    document.addEventListener("pointerleave", handlePointerLeave);

    return () => {
      window.cancelAnimationFrame(frameId);
      window.removeEventListener("pointermove", handlePointerMove);
      document.removeEventListener("pointerleave", handlePointerLeave);
    };
  }, []);

  function startWelcomeTransition(userFullName: string, targetRoute: string) {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timing = reduced ? TIMING.reduced : TIMING.full;

    const schedule = (delay: number, callback: () => void) => {
      timersRef.current.push(window.setTimeout(callback, delay));
    };

    setAuthenticatedName(userFullName);
    setPhase(timing.leaving > 0 ? "leaving" : "welcome");
    window.scrollTo({ top: 0 });

    schedule(timing.leaving, () => {
      if (aliveRef.current) {
        setPhase("welcome");
      }
    });

    schedule(timing.leaving + timing.welcome, () => {
      if (aliveRef.current && timing.handoff > 0) {
        setPhase("handoff");
      }
    });

    schedule(timing.leaving + timing.welcome + timing.handoff, () => {
      if (aliveRef.current) {
        router.replace(targetRoute);
      }
    });
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busyRef.current) {
      return;
    }

    busyRef.current = true;
    setError(null);
    setStatus("submitting");

    try {
      const response = await api.login(email, password);
      if (!aliveRef.current) {
        return;
      }
      setStatus("success");
      startWelcomeTransition(response.user.full_name, getPostAuthRoute(response.user, nextPath));
    } catch (err) {
      if (!aliveRef.current) {
        return;
      }
      busyRef.current = false;
      setStatus("idle");
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Unable to reach the VAIDH backend. Check that the API server is running.");
      }
      passwordRef.current?.focus();
    }
  }

  const locked = status !== "idle";
  const showPanel = phase === "form" || phase === "leaving";
  const emailId = `${id}-email`;
  const passwordId = `${id}-password`;
  const formErrorId = `${id}-form-error`;

  return (
    <main ref={rootRef} className="vaidh-login">
      <LegalWorkspaceScene />

      <div className="vl-layout">
        <div className="vl-hero">
          <div className="vl-brand">
            <VaidhMark tone="dark" className="vl-brand-mark vl-mark-in" />
            <span className="vl-brand-wordmark vl-brand-in" style={cssVars({ "--d": "0.15s" })}>
              VAIDH
            </span>
          </div>

          <div className="vl-hero-copy">
            <p className="vl-eyebrow vl-eyebrow--gold vl-rise" style={cssVars({ "--d": "0.6s" })}>
              <span className="vl-eyebrow-rule" aria-hidden="true" />
              The legal workspace
            </p>
            <p className="vl-headline vl-rise" style={cssVars({ "--d": "0.75s" })}>
              Every matter, <em>in its proper order.</em>
            </p>
          </div>
        </div>

        <div className="vl-panel-slot">
          {showPanel ? (
            <div className={phase === "leaving" ? "vl-panel-out" : "vl-panel-in"}>
              <div className="vl-depth" style={cssVars({ "--depth": -7 })}>
                <div className="vl-panel-float vl-panel-stack">
                  <div
                    aria-hidden="true"
                    className="vl-paper-grain vl-sheet vl-sheet--back"
                  />
                  <div
                    aria-hidden="true"
                    className="vl-paper-grain vl-sheet vl-sheet--mid"
                  />

                  <section
                    aria-labelledby="signin-heading"
                    inert={phase === "leaving"}
                    className="vl-paper-grain vl-panel"
                  >
                    <p
                      className="vl-eyebrow vl-eyebrow--gold-deep vl-rise"
                      style={cssVars({ "--d": "1.15s" })}
                    >
                      <span className="vl-eyebrow-rule" aria-hidden="true" />
                      Sign in
                    </p>
                    <h1
                      id="signin-heading"
                      className="vl-panel-title vl-rise"
                      style={cssVars({ "--d": "1.25s" })}
                    >
                      Enter your workspace<span className="vl-panel-title-dot">.</span>
                    </h1>

                    <form
                      onSubmit={handleSubmit}
                      aria-busy={status === "submitting"}
                      className="vl-form"
                    >
                      <div className="vl-rise" style={cssVars({ "--d": "1.35s" })}>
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
                            readOnly={locked}
                            value={email}
                            onChange={(e) => {
                              setEmail(e.target.value);
                              if (error) {
                                setError(null);
                              }
                            }}
                            placeholder="name@firm.example"
                            className="vl-input"
                          />
                        </div>
                      </div>

                      <div className="vl-field-group vl-rise" style={cssVars({ "--d": "1.45s" })}>
                        <label htmlFor={passwordId} className="vl-label">
                          Password
                        </label>
                        <div className="vl-field vl-field--password">
                          <input
                            ref={passwordRef}
                            id={passwordId}
                            name="password"
                            type={showPassword ? "text" : "password"}
                            autoComplete="current-password"
                            required
                            readOnly={locked}
                            value={password}
                            onChange={(e) => {
                              setPassword(e.target.value);
                              if (error) {
                                setError(null);
                              }
                            }}
                            placeholder="Your password"
                            className="vl-input vl-input--password"
                          />
                          <button
                            type="button"
                            onClick={() => setShowPassword((prev) => !prev)}
                            aria-label={showPassword ? "Hide password" : "Show password"}
                            aria-pressed={showPassword}
                            title={showPassword ? "Hide password" : "Show password"}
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

                      <FieldMessage id={formErrorId} message={error} />

                      <div className="vl-submit-wrap vl-rise" style={cssVars({ "--d": "1.55s" })}>
                        <button
                          type="submit"
                          disabled={locked}
                          aria-describedby={error ? formErrorId : undefined}
                          className={`vl-submit${status === "success" ? " is-success" : ""}`}
                        >
                          <span aria-hidden="true" className="vl-submit-bar" />
                          {status === "submitting" ? (
                            <span aria-hidden="true" className="vl-submit-progress" />
                          ) : null}
                          <span aria-live="polite">
                            {status === "submitting"
                              ? "Signing in"
                              : status === "success"
                                ? "Signed in"
                                : "Sign in"}
                          </span>
                          {status === "submitting" ? (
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
                          ) : status === "success" ? (
                            <svg
                              viewBox="0 0 24 24"
                              fill="none"
                              aria-hidden="true"
                              className="vl-submit-icon vl-pop-in"
                            >
                              <path
                                d="M20 6L9 17l-5-5"
                                stroke="currentColor"
                                strokeWidth="2.2"
                                strokeLinecap="round"
                                strokeLinejoin="round"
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

                      <p className="vl-security-note vl-rise" style={cssVars({ "--d": "1.65s" })}>
                        <svg
                          viewBox="0 0 20 20"
                          fill="none"
                          aria-hidden="true"
                          className="vl-security-icon"
                        >
                          <path
                            d="M10 2.25l6 2.5v4.75c0 3.92-2.55 7.1-6 8.25-3.45-1.15-6-4.33-6-8.25V4.75l6-2.5z"
                            stroke="currentColor"
                            strokeWidth="1.5"
                            strokeLinejoin="round"
                          />
                          <path
                            d="M7.5 10l1.75 1.75L12.75 8.25"
                            stroke="currentColor"
                            strokeWidth="1.5"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                        <span>
                          Protected by HttpOnly session cookies and server-enforced authorization.
                        </span>
                      </p>

                      <p
                        className="muted-sm vl-rise"
                        style={{
                          ...cssVars({ "--d": "1.7s" }),
                          marginTop: "0.75rem",
                          display: "flex",
                          justifyContent: "space-between",
                          gap: "0.75rem",
                          flexWrap: "wrap",
                        }}
                      >
                        <Link href={nextPath ? `/register?next=${encodeURIComponent(nextPath)}` : "/register"}>
                          Create an account
                        </Link>
                        <Link href="/forgot-password">Forgot password?</Link>
                      </p>

                      {demoAccounts.length > 0 ? (
                        <details
                          className="muted-sm vl-rise"
                          style={{
                            ...cssVars({ "--d": "1.75s" }),
                            marginTop: "0.85rem",
                            borderTop: "1px solid rgba(15, 29, 51, 0.12)",
                            paddingTop: "0.75rem",
                          }}
                        >
                          <summary style={{ cursor: "pointer", fontWeight: 500 }}>
                            Evaluation demo accounts
                          </summary>
                          <p style={{ margin: "0.45rem 0 0.5rem", fontSize: "0.78rem", lineHeight: 1.4 }}>
                            Fictional accounts for evaluation only. Passwords are supplied
                            separately by the deployment administrator and are never exposed here.
                          </p>
                          <div style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
                            {demoAccounts.map((acc) => (
                              <button
                                key={acc.email}
                                type="button"
                                disabled={locked}
                                onClick={() => {
                                  setEmail(acc.email);
                                  setError(null);
                                  passwordRef.current?.focus();
                                }}
                                style={{
                                  textAlign: "left",
                                  background: "rgba(15, 29, 51, 0.04)",
                                  border: "1px solid rgba(15, 29, 51, 0.1)",
                                  borderRadius: "6px",
                                  padding: "0.4rem 0.6rem",
                                  cursor: locked ? "default" : "pointer",
                                  color: "inherit",
                                  font: "inherit",
                                  fontSize: "0.78rem",
                                  lineHeight: 1.35,
                                }}
                              >
                                <strong>{acc.name}</strong> · {formatLabel(acc.role)} ({acc.firm_name})
                                <br />
                                <span style={{ opacity: 0.78 }}>{acc.email}</span>
                              </button>
                            ))}
                          </div>
                        </details>
                      ) : null}
                    </form>
                  </section>
                </div>
              </div>
            </div>
          ) : null}
        </div>
      </div>

      {phase !== "form" ? (
        <div className="vl-veil" data-phase={phase}>
          {phase === "welcome" || phase === "handoff" ? (
            <WelcomeOverlay name={authenticatedName} leaving={phase === "handoff"} />
          ) : null}
        </div>
      ) : null}
    </main>
  );
}
