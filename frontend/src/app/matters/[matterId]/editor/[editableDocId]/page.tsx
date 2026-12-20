"use client";

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { DashboardSidebar, type DocumentViewKey } from "@/components/DashboardSidebar";
import { StatusPanel } from "@/components/StatusPanel";
import {
  StructuredDocumentEditor,
  type EditorContextMeta,
} from "@/components/StructuredDocumentEditor";
import { VaidhMark } from "@/components/VaidhMark";
import { formatLabel } from "@/lib/format";
import { ApiError, api } from "@/lib/api";
import type { UserSummary } from "@/lib/types";

function parseDocumentView(search: string): DocumentViewKey {
  const raw = new URLSearchParams(search).get("view");
  if (raw === "history" || raw === "comments" || raw === "references") {
    return raw;
  }
  return "editor";
}

export default function DocumentEditorPage() {
  const params = useParams<{ matterId: string; editableDocId: string }>();
  const router = useRouter();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [matterName, setMatterName] = useState<string>(params.matterId);
  const [firmName, setFirmName] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const [activeView, setActiveView] = useState<DocumentViewKey>("editor");
  const [docMeta, setDocMeta] = useState<EditorContextMeta>({
    title: "Document",
    revisionCount: 0,
    commentCount: 0,
    referenceCount: 0,
    isDirty: false,
  });
  const isDirtyRef = useRef(false);

  // Authoritative URL <-> state synchronization for ?view= (supports Back, Forward, and refresh).
  useEffect(() => {
    if (typeof window === "undefined") return;
    const syncFromUrl = () => {
      setActiveView(parseDocumentView(window.location.search));
    };
    syncFromUrl();
    window.addEventListener("popstate", syncFromUrl);
    return () => window.removeEventListener("popstate", syncFromUrl);
  }, []);

  const handleSelectView = useCallback((nextView: DocumentViewKey) => {
    setActiveView(nextView);
    if (typeof window === "undefined") return;
    const currentUrlView = parseDocumentView(window.location.search);
    if (nextView === currentUrlView) return;
    const url = new URL(window.location.href);
    if (nextView === "editor") {
      url.searchParams.delete("view");
    } else {
      url.searchParams.set("view", nextView);
    }
    window.history.pushState(null, "", url.toString());
  }, []);

  useEffect(() => {
    let active = true;
    async function loadUser() {
      try {
        const currentUser = await api.me();
        if (!active) return;
        setUser(currentUser);

        // Fetch matter metadata once for sidebar context and print footer; fall back silently to matterId.
        try {
          const detail = await api.getMatter(params.matterId);
          if (active) {
            if (detail.name) {
              setMatterName(detail.name);
            }
            const authoritativeFirmName = detail.firm_name?.trim();
            setFirmName(authoritativeFirmName || undefined);
          }
        } catch {
          // Keep matterId fallback so sidebar never blocks editing.
        }
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(err instanceof ApiError ? err.message : "Authentication required.");
      } finally {
        if (active) setLoading(false);
      }
    }
    loadUser();
    return () => {
      active = false;
    };
  }, [params.matterId, router]);

  const handleContextChange = useCallback((meta: EditorContextMeta) => {
    isDirtyRef.current = meta.isDirty;
    setDocMeta((prev) => {
      if (
        prev.title === meta.title &&
        prev.revisionCount === meta.revisionCount &&
        prev.commentCount === meta.commentCount &&
        prev.referenceCount === meta.referenceCount &&
        prev.isDirty === meta.isDirty
      ) {
        return prev;
      }
      return meta;
    });
  }, []);

  const confirmLeaveIfDirty = useCallback(() => {
    if (!isDirtyRef.current) return true;
    return window.confirm("You have unsaved changes. Leave the editor and discard them?");
  }, []);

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
          onBeforeNavigate={confirmLeaveIfDirty}
          context={{
            kind: "document",
            matterId: params.matterId,
            matterName,
            documentTitle: docMeta.title || "Untitled draft",
            activeView,
            onSelectView: handleSelectView,
            revisionCount: docMeta.revisionCount,
            commentCount: docMeta.commentCount,
            referenceCount: docMeta.referenceCount,
          }}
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
            <span className="vd-topbar-title">Document Editor</span>
          </div>

          {firmRoleSummary && (
            <div className="vd-topbar-context">
              <span className="vd-topbar-context-dot" aria-hidden="true" />
              <span>{firmRoleSummary}</span>
            </div>
          )}
        </header>

        <main className="vd-main ed-page-main">
          <div className="vd-container">
            {loading && (
              <StatusPanel title="Loading editor" message="Verifying session..." />
            )}
            {!loading && error && (
              <StatusPanel title="Access unavailable" message={error} tone="error" />
            )}
            {!loading && !error && user && (
              <StructuredDocumentEditor
                matterId={params.matterId}
                editableDocId={params.editableDocId}
                firmName={firmName}
                activeView={activeView}
                onViewChange={handleSelectView}
                onContextChange={handleContextChange}
              />
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
