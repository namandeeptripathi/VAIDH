"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { StatusPanel } from "@/components/StatusPanel";
import { StructuredDocumentEditor } from "@/components/StructuredDocumentEditor";
import { ApiError, api } from "@/lib/api";
import type { UserSummary } from "@/lib/types";

export default function DocumentEditorPage() {
  const params = useParams<{ matterId: string; editableDocId: string }>();
  const router = useRouter();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function loadUser() {
      try {
        const currentUser = await api.me();
        if (!active) return;
        setUser(currentUser);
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
  }, [router]);

  return (
    <>
      {user && <AppHeader user={user} />}
      <main className="container container-wide">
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
          />
        )}
      </main>
    </>
  );
}
