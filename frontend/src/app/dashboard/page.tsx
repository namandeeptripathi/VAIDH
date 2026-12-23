"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { DashboardSidebar } from "@/components/DashboardSidebar";
import { MattersSection } from "@/components/MattersSection";
import { StatusPanel } from "@/components/StatusPanel";
import { VaidhMark } from "@/components/VaidhMark";
import { userNeedsOnboarding } from "@/lib/accountFlows";
import { formatLabel } from "@/lib/format";
import { ApiError, api } from "@/lib/api";
import type { MatterSummary, UserSummary } from "@/lib/types";

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function DashboardLoadingSkeleton() {
  return (
    <div className="vd-skeleton" role="status" aria-live="polite" aria-label="Loading workspace">
      <div className="vd-skeleton-eyebrow vd-skel" />
      <div className="vd-skeleton-title vd-skel" />
      <div className="vd-skeleton-subtitle vd-skel" />

      <div className="vd-skeleton-metrics">
        <div className="vd-skeleton-card vd-skel" />
        <div className="vd-skeleton-card vd-skel" />
        <div className="vd-skeleton-card vd-skel" />
      </div>

      <div className="vd-skeleton-table">
        <div className="vd-skeleton-row vd-skel" />
        <div className="vd-skeleton-row vd-skel" />
        <div className="vd-skeleton-row vd-skel" />
        <div className="vd-skeleton-row vd-skel" />
      </div>
      <span className="sr-only">Fetching your authorized matters...</span>
    </div>
  );
}

export default function DashboardPage() {
  const router = useRouter();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [matters, setMatters] = useState<MatterSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [greeting, setGreeting] = useState("Welcome back");

  useEffect(() => {
    setGreeting(getGreeting());
  }, []);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const currentUser = await api.me();
      if (userNeedsOnboarding(currentUser)) {
        router.replace("/onboarding");
        return;
      }
      const authorizedMatters = await api.listMatters();
      setUser(currentUser);
      setMatters(authorizedMatters);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
        return;
      }
      setError(
        err instanceof ApiError
          ? err.message
          : "Failed to load authorized matters from the backend.",
      );
    } finally {
      setLoading(false);
    }
  }, [router]);

  const refreshMatters = useCallback(async () => {
    try {
      const authorizedMatters = await api.listMatters();
      setMatters(authorizedMatters);
    } catch {
      // Non-fatal: navigation to newly created matter proceeds cleanly.
    }
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

  const availableRoles = useMemo(() => {
    const unique = new Set<string>();
    for (const matter of matters) {
      if (matter.role) unique.add(matter.role);
    }
    return Array.from(unique).sort((a, b) => a.localeCompare(b));
  }, [matters]);

  const activeMatterCount = useMemo(() => {
    return matters.filter((m) => m.status?.toLowerCase() === "active").length;
  }, [matters]);

  if (loading) {
    return (
      <div className="vaidh-dash vd-layout vd-layout--state">
        <div className="vd-sidebar-placeholder" aria-hidden="true">
          <div className="vd-sidebar-placeholder-brand">
            <VaidhMark tone="dark" className="vd-sidebar-mark" />
            <span className="vd-sidebar-wordmark">VAIDH</span>
          </div>
        </div>
        <div className="vd-content-area">
          <header className="vd-topbar">
            <span className="vd-topbar-title">Dashboard</span>
          </header>
          <main className="vd-main">
            <div className="vd-container">
              <DashboardLoadingSkeleton />
            </div>
          </main>
        </div>
      </div>
    );
  }

  if (error || !user) {
    return (
      <div className="vaidh-dash vd-layout vd-layout--state">
        <div className="vd-sidebar-placeholder" aria-hidden="true">
          <div className="vd-sidebar-placeholder-brand">
            <VaidhMark tone="dark" className="vd-sidebar-mark" />
            <span className="vd-sidebar-wordmark">VAIDH</span>
          </div>
        </div>
        <div className="vd-content-area">
          <header className="vd-topbar">
            <span className="vd-topbar-title">Dashboard</span>
          </header>
          <main className="vd-main">
            <div className="vd-container vd-error-wrap">
              <StatusPanel
                title="Unable to load dashboard"
                message={error ?? "Authentication required."}
                tone="error"
              />
              <button
                type="button"
                className="vd-btn-primary vd-retry-btn"
                onClick={loadDashboard}
              >
                <span aria-hidden="true" className="vd-btn-gold-bar" />
                <span>Retry</span>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M4 12a8 8 0 0114.3-4.9M20 4v4h-4M20 12a8 8 0 01-14.3 4.9M4 20v-4h4"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
              </button>
            </div>
          </main>
        </div>
      </div>
    );
  }

  const firstName = user.full_name.trim().split(/\s+/)[0] || user.full_name;
  const firmRoleSummary = user.firms
    .map((f) => formatLabel(f.role))
    .filter((v, i, arr) => arr.indexOf(v) === i)
    .join(" · ");

  return (
    <div className="vaidh-dash vd-layout">
      <DashboardSidebar
        user={user}
        matterCount={matters.length}
        mobileOpen={sidebarOpen}
        onCloseMobile={() => setSidebarOpen(false)}
      />

      <div className="vd-content-area">
        {/* Refined Top Bar */}
        <header className="vd-topbar">
          <div className="vd-topbar-left">
            <button
              type="button"
              className="vd-mobile-menu-btn"
              aria-expanded={sidebarOpen}
              aria-controls="dashboard-sidebar"
              aria-label="Open navigation menu"
              onClick={() => setSidebarOpen(true)}
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <path
                  d="M4 7h16M4 12h16M4 17h16"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <div className="vd-topbar-brand-mobile" aria-hidden="true">
              <VaidhMark tone="light" className="vd-topbar-mark-mobile" />
              <span>VAIDH</span>
            </div>
            <span className="vd-topbar-title">Dashboard</span>
          </div>

          {firmRoleSummary && (
            <div className="vd-topbar-context">
              <span className="vd-topbar-context-dot" aria-hidden="true" />
              <span>{firmRoleSummary}</span>
            </div>
          )}
        </header>

        <main className="vd-main">
          <div className="vd-container">
            {/* Editorial Welcome Section */}
            <section className="vd-welcome" aria-labelledby="dashboard-heading">
              <p className="vd-eyebrow">
                <span className="vd-eyebrow-rule" aria-hidden="true" />
                The legal workspace
              </p>
              <h1 id="dashboard-heading" className="vd-title">
                {greeting}, <em>{firstName}.</em>
              </h1>
              <p className="vd-subtitle">
                Review and open the legal matters authorized for your active workspace access.
              </p>
            </section>

            {/* Summary Metric Cards (strictly API-derived) */}
            <section className="vd-metrics-grid" aria-label="Workspace summary">
              <article className="vd-metric-card">
                <div className="vd-metric-card-top">
                  <span className="vd-metric-label">Total matters</span>
                  <span className="vd-metric-accent" aria-hidden="true" />
                </div>
                <p className="vd-metric-value">{matters.length}</p>
                <p className="vd-metric-note">Authorized for your account</p>
              </article>

              {matters.length > 0 && (
                <article className="vd-metric-card">
                  <div className="vd-metric-card-top">
                    <span className="vd-metric-label">Active matters</span>
                    <span className="vd-metric-accent" aria-hidden="true" />
                  </div>
                  <p className="vd-metric-value">{activeMatterCount}</p>
                  <p className="vd-metric-note">Currently open and active</p>
                </article>
              )}

              {availableRoles.length > 0 && (
                <article className="vd-metric-card">
                  <div className="vd-metric-card-top">
                    <span className="vd-metric-label">Assigned roles</span>
                    <span className="vd-metric-accent" aria-hidden="true" />
                  </div>
                  <p className="vd-metric-value">{availableRoles.length}</p>
                  <p className="vd-metric-note">
                    {availableRoles.map(formatLabel).join(", ")}
                  </p>
                </article>
              )}
            </section>

            {/* Matter Management Section */}
            <MattersSection
              matters={matters}
              user={user}
              onMattersUpdated={refreshMatters}
              eyebrow="Register"
              heading="Authorized matters"
              headingId="matters-heading"
            />
          </div>
        </main>
      </div>
    </div>
  );
}
