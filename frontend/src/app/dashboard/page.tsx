"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AppHeader } from "@/components/AppHeader";
import { StatusPanel } from "@/components/StatusPanel";
import { ApiError, api } from "@/lib/api";
import type { MatterSummary, UserSummary } from "@/lib/types";

export default function DashboardPage() {
  const router = useRouter();
  const [user, setUser] = useState<UserSummary | null>(null);
  const [matters, setMatters] = useState<MatterSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const currentUser = await api.me();
        const authorizedMatters = await api.listMatters();
        if (!active) return;
        setUser(currentUser);
        setMatters(authorizedMatters);
      } catch (err) {
        if (!active) return;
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
        if (active) setLoading(false);
      }
    }
    load();
    return () => {
      active = false;
    };
  }, [router]);

  if (loading) {
    return (
      <main className="container">
        <StatusPanel title="Loading workspace" message="Fetching your authorized matters..." />
      </main>
    );
  }

  if (error || !user) {
    return (
      <main className="container">
        <StatusPanel
          title="Unable to load dashboard"
          message={error ?? "Authentication required."}
          tone="error"
        />
      </main>
    );
  }

  return (
    <>
      <AppHeader user={user} />
      <main className="container">
        <h1 className="page-title">Authorized Matters</h1>
        <p className="page-subtitle">
          Showing only matters permitted for your active firm and matter memberships.
        </p>

        {matters.length === 0 ? (
          <StatusPanel
            title="No assigned matters"
            message="You do not currently have active access to any matters."
          />
        ) : (
          <div className="matter-grid">
            {matters.map((matter) => (
              <Link
                key={matter.id}
                href={`/matters/${encodeURIComponent(matter.id)}`}
                className="matter-card"
              >
                <h3>{matter.name}</h3>
                <div className="matter-card-meta">
                  {matter.firm_name} &middot; {matter.id}
                </div>
                <span className="badge">{matter.role}</span>
              </Link>
            ))}
          </div>
        )}
      </main>
    </>
  );
}
