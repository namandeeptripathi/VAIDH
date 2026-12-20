"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { VaidhMark } from "@/components/VaidhMark";
import { api } from "@/lib/api";
import { dispatchVaidhLogoutEvent } from "@/lib/realtime";
import type { UserSummary } from "@/lib/types";

export type MatterSectionKey = "all" | "drafts" | "documents" | "members";
export type DocumentViewKey = "editor" | "history" | "comments" | "references";

export type SidebarContext =
  | {
      kind: "global";
      matterCount?: number;
    }
  | {
      kind: "matter";
      matterId: string;
      matterName: string;
      activeSection: MatterSectionKey;
      onSelectSection: (section: MatterSectionKey) => void;
      memberCount?: number;
    }
  | {
      kind: "document";
      matterId: string;
      matterName: string;
      documentTitle: string;
      activeView: DocumentViewKey;
      onSelectView: (view: DocumentViewKey) => void;
      revisionCount?: number;
      commentCount?: number;
      referenceCount?: number;
    };

interface DashboardSidebarProps {
  user: UserSummary;
  matterCount?: number;
  context?: SidebarContext;
  onBeforeNavigate?: () => boolean;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

function formatRoleLabel(role: string): string {
  return role
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");
}

function getInitials(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "U";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export function DashboardSidebar({
  user,
  matterCount = 0,
  context,
  onBeforeNavigate,
  mobileOpen,
  onCloseMobile,
}: DashboardSidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const [signingOut, setSigningOut] = useState(false);

  const resolvedContext: SidebarContext = context ?? {
    kind: "global",
    matterCount,
  };

  const isDashboardActive = pathname === "/dashboard";
  const isMattersExact = pathname === "/matters";
  const isMattersActive = isMattersExact || pathname.startsWith("/matters/");

  useEffect(() => {
    if (!mobileOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCloseMobile();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [mobileOpen, onCloseMobile]);

  function handleGuardedLinkClick(event: React.MouseEvent<HTMLAnchorElement>) {
    if (onBeforeNavigate && !onBeforeNavigate()) {
      event.preventDefault();
      return;
    }
    onCloseMobile();
  }

  async function handleLogout() {
    if (signingOut) return;
    if (onBeforeNavigate && !onBeforeNavigate()) {
      return;
    }
    setSigningOut(true);
    dispatchVaidhLogoutEvent();
    try {
      await api.logout();
    } finally {
      router.replace("/login");
    }
  }

  const firmLabel = user.firms.map((f) => f.name).join(", ") || "No active firm";
  const primaryRole = user.firms[0]?.role ? formatRoleLabel(user.firms[0].role) : null;
  const initials = getInitials(user.full_name);

  return (
    <>
      {mobileOpen && (
        <div
          className="vd-sidebar-backdrop"
          onClick={onCloseMobile}
          aria-hidden="true"
        />
      )}

      <aside
        id="dashboard-sidebar"
        className={`vd-sidebar${mobileOpen ? " is-open" : ""}`}
        aria-label="Workspace navigation"
      >
        <div className="vd-sidebar-top">
          {/* Brand Header */}
          <div className="vd-sidebar-brand-row">
            <Link
              href="/dashboard"
              className="vd-sidebar-brand"
              aria-label="VAIDH Dashboard"
              onClick={handleGuardedLinkClick}
            >
              <VaidhMark tone="dark" className="vd-sidebar-mark" />
              <span className="vd-sidebar-wordmark">VAIDH</span>
            </Link>

            <button
              type="button"
              className="vd-sidebar-close"
              onClick={onCloseMobile}
              aria-label="Close navigation menu"
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <path
                  d="M6 6l12 12M18 6L6 18"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinecap="round"
                />
              </svg>
            </button>
          </div>

          {/* Context Header */}
          {resolvedContext.kind === "global" && (
            <div className="vd-sidebar-firm" title={firmLabel}>
              <span className="vd-sidebar-firm-label">Practice / Firm</span>
              <span className="vd-sidebar-firm-name">{firmLabel}</span>
            </div>
          )}

          {resolvedContext.kind === "matter" && (
            <>
              <Link
                href="/matters"
                className="vd-sidebar-back"
                onClick={handleGuardedLinkClick}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M15 6l-6 6 6 6"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                <span>All Matters</span>
              </Link>

              <div className="vd-sidebar-firm vd-sidebar-context-card" title={resolvedContext.matterName}>
                <span className="vd-sidebar-firm-label">Matter</span>
                <span className="vd-sidebar-context-title">{resolvedContext.matterName}</span>
                <span className="vd-sidebar-context-meta">{resolvedContext.matterId}</span>
              </div>
            </>
          )}

          {resolvedContext.kind === "document" && (
            <>
              <Link
                href={`/matters/${encodeURIComponent(resolvedContext.matterId)}?tab=drafts`}
                className="vd-sidebar-back"
                onClick={handleGuardedLinkClick}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M15 6l-6 6 6 6"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                <span>Back to Matter</span>
              </Link>

              <div className="vd-sidebar-firm vd-sidebar-context-card" title={resolvedContext.documentTitle}>
                <span className="vd-sidebar-firm-label">Document</span>
                <span className="vd-sidebar-context-title">{resolvedContext.documentTitle}</span>
                <span className="vd-sidebar-context-meta">{resolvedContext.matterName}</span>
              </div>
            </>
          )}

          {/* Contextual Navigation Items */}
          {resolvedContext.kind === "global" && (
            <nav className="vd-sidebar-nav" aria-label="Primary navigation">
              <span className="vd-sidebar-section-label">
                <span className="vd-sidebar-section-rule" aria-hidden="true" />
                Workspace
              </span>

              <Link
                href="/dashboard"
                className={`vd-nav-item${isDashboardActive ? " is-active" : ""}`}
                aria-current={isDashboardActive ? "page" : undefined}
                onClick={handleGuardedLinkClick}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <rect x="3" y="3" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                  <rect x="14" y="3" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                  <rect x="3" y="14" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                  <rect x="14" y="14" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                </svg>
                <span className="vd-nav-label">Dashboard</span>
              </Link>

              <Link
                href="/matters"
                className={`vd-nav-item${isMattersActive ? " is-active" : ""}`}
                aria-current={isMattersExact ? "page" : isMattersActive ? "true" : undefined}
                onClick={handleGuardedLinkClick}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M3 7a1.5 1.5 0 011.5-1.5H9l2 2h8.5A1.5 1.5 0 0121 9v8.5a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 17.5V7z"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinejoin="round"
                  />
                </svg>
                <span className="vd-nav-label">Matters</span>
                {(resolvedContext.matterCount ?? 0) > 0 && (
                  <span className="vd-nav-count" aria-label={`${resolvedContext.matterCount} matters`}>
                    {resolvedContext.matterCount}
                  </span>
                )}
              </Link>

              <Link
                href="/invitations/accept"
                className={`vd-nav-item${pathname === "/invitations/accept" ? " is-active" : ""}`}
                aria-current={pathname === "/invitations/accept" ? "page" : undefined}
                onClick={handleGuardedLinkClick}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M4 6h16v12H4zM4 7l8 6 8-6"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                <span className="vd-nav-label">Accept Invitation</span>
              </Link>
            </nav>
          )}

          {resolvedContext.kind === "matter" && (
            <nav className="vd-sidebar-nav" aria-label="Matter sections">
              <span className="vd-sidebar-section-label">
                <span className="vd-sidebar-section-rule" aria-hidden="true" />
                Matter Workspace
              </span>

              {(
                [
                  {
                    id: "all",
                    label: "Overview",
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <rect x="3" y="3" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                        <rect x="14" y="3" width="7" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                        <rect x="3" y="14" width="18" height="7" rx="1" stroke="currentColor" strokeWidth="1.6" />
                      </svg>
                    ),
                  },
                  {
                    id: "drafts",
                    label: "Editable Drafts",
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <path
                          d="M14 3H6a1.5 1.5 0 00-1.5 1.5v15A1.5 1.5 0 006 21h12a1.5 1.5 0 001.5-1.5V8.5L14 3z"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinejoin="round"
                        />
                        <path d="M14 3v5.5h5.5M8.5 13h7M8.5 16.5h4.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                      </svg>
                    ),
                  },
                  {
                    id: "documents",
                    label: "Documents",
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <path
                          d="M3 7a1.5 1.5 0 011.5-1.5H9l2 2h8.5A1.5 1.5 0 0121 9v8.5a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 17.5V7z"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinejoin="round"
                        />
                      </svg>
                    ),
                  },
                  {
                    id: "members",
                    label: "Members",
                    count: resolvedContext.memberCount,
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <circle cx="9" cy="8" r="3" stroke="currentColor" strokeWidth="1.6" />
                        <path d="M3.5 19c0-2.8 2.5-5 5.5-5s5.5 2.2 5.5 5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                        <circle cx="17" cy="9" r="2.2" stroke="currentColor" strokeWidth="1.5" />
                        <path d="M16.5 14.3c2.2.2 4 2 4 4.2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                      </svg>
                    ),
                  },
                ] as Array<{
                  id: MatterSectionKey;
                  label: string;
                  count?: number;
                  icon: React.ReactNode;
                }>
              ).map((item) => {
                const isActive = resolvedContext.activeSection === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`vd-nav-item vd-nav-btn${isActive ? " is-active" : ""}`}
                    aria-current={isActive ? "page" : undefined}
                    onClick={() => {
                      resolvedContext.onSelectSection(item.id);
                      onCloseMobile();
                    }}
                  >
                    {item.icon}
                    <span className="vd-nav-label">{item.label}</span>
                    {typeof item.count === "number" && item.count > 0 && (
                      <span className="vd-nav-count">{item.count}</span>
                    )}
                  </button>
                );
              })}
            </nav>
          )}

          {resolvedContext.kind === "document" && (
            <nav className="vd-sidebar-nav" aria-label="Document views">
              <span className="vd-sidebar-section-label">
                <span className="vd-sidebar-section-rule" aria-hidden="true" />
                Document Workspace
              </span>

              {(
                [
                  {
                    id: "editor",
                    label: "Editor",
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <path
                          d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4L16.5 3.5z"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        />
                      </svg>
                    ),
                  },
                  {
                    id: "history",
                    label: "History",
                    count: resolvedContext.revisionCount,
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <circle cx="12" cy="12" r="8.5" stroke="currentColor" strokeWidth="1.6" />
                        <path d="M12 7.5V12l3 2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    ),
                  },
                  {
                    id: "comments",
                    label: "Comments",
                    count: resolvedContext.commentCount,
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <path
                          d="M20 12c0 4-3.6 7-8 7a9.4 9.4 0 01-3.3-.6L4 20l1.2-3.7A6.5 6.5 0 014 12c0-4 3.6-7 8-7s8 3 8 7z"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinejoin="round"
                        />
                      </svg>
                    ),
                  },
                  {
                    id: "references",
                    label: "References",
                    count: resolvedContext.referenceCount,
                    icon: (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <path
                          d="M10 13a5 5 0 007.1.1l2.8-2.8a5 5 0 00-7.1-7.1L11.2 4.8M14 11a5 5 0 00-7.1-.1L4.1 13.7a5 5 0 007.1 7.1l1.6-1.6"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinecap="round"
                        />
                      </svg>
                    ),
                  },
                ] as Array<{
                  id: DocumentViewKey;
                  label: string;
                  count?: number;
                  icon: React.ReactNode;
                }>
              ).map((item) => {
                const isActive = resolvedContext.activeView === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`vd-nav-item vd-nav-btn${isActive ? " is-active" : ""}`}
                    aria-current={isActive ? "page" : undefined}
                    onClick={() => {
                      resolvedContext.onSelectView(item.id);
                      onCloseMobile();
                    }}
                  >
                    {item.icon}
                    <span className="vd-nav-label">{item.label}</span>
                    {typeof item.count === "number" && item.count > 0 && (
                      <span className="vd-nav-count">{item.count}</span>
                    )}
                  </button>
                );
              })}
            </nav>
          )}
        </div>

        {/* User Profile & Sign Out */}
        <div className="vd-sidebar-footer">
          <div className="vd-sidebar-user">
            <span className="vd-sidebar-avatar" aria-hidden="true">
              {initials}
            </span>
            <div className="vd-sidebar-user-meta">
              <span className="vd-sidebar-user-name" title={user.full_name}>
                {user.full_name}
              </span>
              <span className="vd-sidebar-user-role" title={primaryRole ?? user.email}>
                {primaryRole ?? user.email}
              </span>
            </div>
          </div>

          <button
            type="button"
            className="vd-sidebar-signout"
            onClick={handleLogout}
            disabled={signingOut}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path
                d="M15 4h3a2 2 0 012 2v12a2 2 0 01-2 2h-3M10 17l5-5-5-5M15 12H3"
                stroke="currentColor"
                strokeWidth="1.6"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <span>{signingOut ? "Signing out..." : "Sign out"}</span>
          </button>
        </div>
      </aside>
    </>
  );
}
