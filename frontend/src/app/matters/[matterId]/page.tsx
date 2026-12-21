"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { DashboardSidebar, type MatterSectionKey } from "@/components/DashboardSidebar";
import { DocumentWorkspace } from "@/components/DocumentWorkspace";
import { EditableDocumentsPanel } from "@/components/EditableDocumentsPanel";
import { MatterMembersPanel } from "@/components/MatterMembersPanel";
import { StatusPanel } from "@/components/StatusPanel";
import { VaidhMark } from "@/components/VaidhMark";
import { userNeedsOnboarding } from "@/lib/accountFlows";
import { formatLabel } from "@/lib/format";
import { ApiError, api } from "@/lib/api";
import type { MatterDetail, MatterMemberItem, UserSummary } from "@/lib/types";

type WorkspaceTab = MatterSectionKey;

function getStatusClass(status: string): string {
  const normalized = status.toLowerCase();
  if (normalized === "active" || normalized === "open") {
    return "matter-status matter-status-active";
  }
  if (normalized === "closed" || normalized === "archived") {
    return "matter-status matter-status-closed";
  }
  return "matter-status";
}

function MatterLoadingSkeleton() {
  return (
    <div className="dash-skeleton" role="status" aria-live="polite" aria-label="Loading matter">
      <div className="dash-skeleton-header">
        <div className="skeleton-line skeleton-eyebrow" />
        <div className="skeleton-line skeleton-title" />
        <div className="skeleton-line skeleton-subtitle" />
      </div>
      <div className="dash-skeleton-grid">
        <div className="skeleton-card" />
        <div className="skeleton-card" />
      </div>
      <span className="sr-only">Verifying access permissions and loading matter...</span>
    </div>
  );
}

export default function MatterDetailPage() {
  const params = useParams<{ matterId: string }>();
  const router = useRouter();
  const matterId = params.matterId;

  const [user, setUser] = useState<UserSummary | null>(null);
  const [matter, setMatter] = useState<MatterDetail | null>(null);
  const [members, setMembers] = useState<MatterMemberItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("all");
  const [showAccessDetails, setShowAccessDetails] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  // Sync active section from URL query on mount and browser Back/Forward.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const readTabFromUrl = () => {
      const raw = new URLSearchParams(window.location.search).get("tab");
      if (raw === "drafts" || raw === "documents" || raw === "members") {
        setActiveTab(raw);
      } else {
        setActiveTab("all");
      }
    };
    readTabFromUrl();
    window.addEventListener("popstate", readTabFromUrl);
    return () => window.removeEventListener("popstate", readTabFromUrl);
  }, []);

  function selectTab(tab: WorkspaceTab) {
    if (tab === activeTab) return;
    setActiveTab(tab);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      if (tab === "all") {
        url.searchParams.delete("tab");
      } else {
        url.searchParams.set("tab", tab);
      }
      window.history.pushState(null, "", url.toString());
    }
  }

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const currentUser = await api.me();
        if (!active) return;
        if (userNeedsOnboarding(currentUser)) {
          router.replace("/onboarding");
          return;
        }
        setUser(currentUser);

        const [detail, memberList] = await Promise.all([
          api.getMatter(matterId),
          api.listMatterMembers(matterId),
        ]);
        if (!active) return;
        setMatter(detail);
        setMembers(memberList);
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to load matter details from the backend.",
        );
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => {
      active = false;
    };
  }, [matterId, router]);

  const firmRoleSummary = user
    ? user.firms
        .map((f) => formatLabel(f.role))
        .filter((v, i, arr) => arr.indexOf(v) === i)
        .join(" · ")
    : "";

  return (
    <div className={`vaidh-dash vd-layout${!user ? " vd-layout--state" : ""}`}>
      {user ? (
        <DashboardSidebar
          user={user}
          context={
            matter
              ? {
                  kind: "matter",
                  matterId: matter.id,
                  matterName: matter.name,
                  activeSection: activeTab,
                  onSelectSection: selectTab,
                  memberCount: members.length,
                }
              : { kind: "global" }
          }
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
            {user && (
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
            )}
            <div className="vd-topbar-brand-mobile" aria-hidden="true">
              <VaidhMark tone="light" className="vd-topbar-mark-mobile" />
              <span>VAIDH</span>
            </div>
            <span className="vd-topbar-title">Matter Workspace</span>
          </div>

          {firmRoleSummary && (
            <div className="vd-topbar-context">
              <span className="vd-topbar-context-dot" aria-hidden="true" />
              <span>{firmRoleSummary}</span>
            </div>
          )}
        </header>

        <main className="vd-main vd-main--flush">
          {loading && (
            <div className="vd-container vd-state-pad">
              <MatterLoadingSkeleton />
            </div>
          )}

          {!loading && error && (
            <div className="vd-container matter-error-wrap">
              <nav className="matter-breadcrumbs" aria-label="Breadcrumb">
                <Link href="/dashboard">Dashboard</Link>
                <span aria-hidden="true">/</span>
                <Link href="/matters">Matters</Link>
                <span aria-hidden="true">/</span>
                <span aria-current="page">Matter</span>
              </nav>
              <StatusPanel title="Access unavailable" message={error} tone="error" />
            </div>
          )}

          {!loading && !error && matter && (
            <>
              {/* Matter overview header band */}
              <section className="matter-hero" aria-labelledby="matter-title">
                <div className="vd-container">
                  <nav className="matter-breadcrumbs" aria-label="Breadcrumb">
                    <Link href="/dashboard">Dashboard</Link>
                    <span aria-hidden="true">/</span>
                    <Link href="/matters">Matters</Link>
                    <span aria-hidden="true">/</span>
                    <span aria-current="page">{matter.name}</span>
                  </nav>

                <div className="matter-hero-main">
                  <div className="matter-hero-copy">
                    <div className="matter-hero-eyebrow">
                      <span className="dash-eyebrow-rule" aria-hidden="true" />
                      <span>{matter.firm_name}</span>
                      <span className="dash-eyebrow-sep" aria-hidden="true">
                        &middot;
                      </span>
                      <span className="matter-hero-ref">{matter.id}</span>
                    </div>

                    <h1 id="matter-title" className="matter-hero-title">
                      {matter.name}
                    </h1>

                    <p className="matter-hero-description">
                      {matter.description || "Authorized legal matter workspace."}
                    </p>
                  </div>

                  <div className="matter-hero-badges">
                    {matter.status && (
                      <span className={getStatusClass(matter.status)}>
                        {formatLabel(matter.status)}
                      </span>
                    )}
                    <span className="badge badge-accent">{formatLabel(matter.role)}</span>
                  </div>
                </div>

                {/* Compact metadata strip from actual backend fields */}
                <dl className="matter-meta-strip">
                  <div className="matter-meta-item">
                    <dt>Firm</dt>
                    <dd>
                      {matter.firm_name} <span className="matter-meta-sub">({matter.firm_id})</span>
                    </dd>
                  </div>
                  <div className="matter-meta-item">
                    <dt>Matter ID</dt>
                    <dd className="matter-meta-mono">{matter.id}</dd>
                  </div>
                  {matter.client_name && (
                    <div className="matter-meta-item">
                      <dt>Client</dt>
                      <dd>{matter.client_name}</dd>
                    </div>
                  )}
                  <div className="matter-meta-item">
                    <dt>Your Role</dt>
                    <dd>{formatLabel(matter.role)}</dd>
                  </div>
                  <div className="matter-meta-item">
                    <dt>Active Members</dt>
                    <dd>{members.length}</dd>
                  </div>
                </dl>
              </div>
            </section>

            {/* Workspace content area — strictly one active tab panel at a time */}
            <div className="vd-container matter-workspace-body">
              {activeTab === "all" && (
                <div className="ws-overview-layout" role="tabpanel" aria-label="Workspace overview">
                  <section className="panel ws-panel ws-overview-card" aria-labelledby="matter-overview-heading">
                    <div className="ws-panel-header">
                      <div>
                        <h2 id="matter-overview-heading" className="ws-panel-title">
                          Matter Overview
                        </h2>
                        <p className="ws-panel-subtitle">
                          {matter.description ||
                            "Authorized legal matter workspace. Select a section below to work on drafts, source documents, or team access."}
                        </p>
                      </div>
                    </div>

                    <div className="ws-overview-grid">
                      <button
                        type="button"
                        className="ws-overview-tile"
                        onClick={() => selectTab("drafts")}
                      >
                        <span className="ws-overview-tile-eyebrow">Authoring</span>
                        <span className="ws-overview-tile-title">Editable Drafts</span>
                        <span className="ws-overview-tile-desc">
                          Create drafts, edit clauses, manage branches, and review immutable revisions.
                        </span>
                      </button>

                      <button
                        type="button"
                        className="ws-overview-tile"
                        onClick={() => selectTab("documents")}
                      >
                        <span className="ws-overview-tile-eyebrow">Repository</span>
                        <span className="ws-overview-tile-title">Documents &amp; Folders</span>
                        <span className="ws-overview-tile-desc">
                          Search, browse folders, upload encrypted originals, and preview files.
                        </span>
                      </button>

                      <button
                        type="button"
                        className="ws-overview-tile"
                        onClick={() => selectTab("members")}
                      >
                        <span className="ws-overview-tile-eyebrow">Access ({members.length})</span>
                        <span className="ws-overview-tile-title">Members</span>
                        <span className="ws-overview-tile-desc">
                          View authorized counsel and inspect your matter-level permissions.
                        </span>
                      </button>
                    </div>
                  </section>
                </div>
              )}

              {activeTab === "drafts" && (
                <div role="tabpanel" aria-label="Editable Drafts">
                  <EditableDocumentsPanel
                    matterId={matter.id}
                    canEdit={matter.permissions.includes("matter.edit")}
                  />
                </div>
              )}

              {activeTab === "documents" && (
                <div role="tabpanel" aria-label="Documents and Folders">
                  <DocumentWorkspace
                    matterId={matter.id}
                    canModify={matter.permissions.includes("matter.upload")}
                    canEdit={matter.permissions.includes("matter.edit")}
                  />
                </div>
              )}

              {activeTab === "members" && (
                <div className="matter-members-layout" role="tabpanel" aria-label="Members">
                  <section className="panel ws-panel" aria-labelledby="members-heading">
                    <div className="ws-panel-header">
                      <div>
                        <h2 id="members-heading" className="ws-panel-title">
                          Active Matter Members
                        </h2>
                        <p className="ws-panel-subtitle">
                          Users authorized to access this matter under server-enforced firm and
                          matter memberships.
                        </p>
                      </div>
                    </div>

                    <MatterMembersPanel
                      matterId={matter.id}
                      members={members}
                      currentUserId={user?.id ?? ""}
                      canManageMembers={matter.permissions.includes("matter.members.manage")}
                      onMembersChanged={setMembers}
                    />

                    {/* Collapsible granted permissions disclosure */}
                    <div className="ws-access-disclosure">
                      <button
                        type="button"
                        className="ws-access-toggle"
                        aria-expanded={showAccessDetails}
                        aria-controls="matter-access-details"
                        onClick={() => setShowAccessDetails((prev) => !prev)}
                      >
                        <span className="ws-access-toggle-label">
                          View access details
                          {matter.permissions.length > 0 && (
                            <span className="ws-access-count">
                              ({matter.permissions.length})
                            </span>
                          )}
                        </span>
                        <svg
                          className={`ws-access-chevron${showAccessDetails ? " is-open" : ""}`}
                          width="15"
                          height="15"
                          viewBox="0 0 24 24"
                          fill="none"
                          aria-hidden="true"
                        >
                          <path
                            d="M6 9l6 6 6-6"
                            stroke="currentColor"
                            strokeWidth="1.7"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      </button>

                      {showAccessDetails && (
                        <div id="matter-access-details" className="ws-access-body">
                          <p className="ws-panel-subtitle">
                            Granted permissions returned by the backend for your current role on
                            this matter.
                          </p>
                          {matter.permissions.length === 0 ? (
                            <p className="muted-sm">No explicit permissions listed.</p>
                          ) : (
                            <div className="permission-list">
                              {matter.permissions.map((perm) => (
                                <span key={perm} className="badge">
                                  {perm}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  </section>
                </div>
              )}
            </div>
          </>
        )}
        </main>
      </div>
    </div>
  );
}
