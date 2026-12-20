"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";
import { dispatchVaidhLogoutEvent } from "@/lib/realtime";
import type { UserSummary } from "@/lib/types";

interface AppHeaderProps {
  user: UserSummary;
}

export function AppHeader({ user }: AppHeaderProps) {
  const router = useRouter();
  const [signingOut, setSigningOut] = useState(false);

  async function handleLogout() {
    setSigningOut(true);
    dispatchVaidhLogoutEvent();
    try {
      await api.logout();
    } finally {
      router.replace("/login");
    }
  }

  const firmLabel = user.firms.map((f) => f.name).join(", ") || "No active firm";

  return (
    <header className="site-header">
      <div className="header-inner">
        <Link href="/dashboard" className="brand">
          VAIDH
        </Link>
        <div className="header-user">
          <div className="user-meta">
            <span className="user-name">{user.full_name}</span>
            <span className="user-firm">{firmLabel}</span>
          </div>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={handleLogout}
            disabled={signingOut}
          >
            {signingOut ? "Signing out..." : "Sign out"}
          </button>
        </div>
      </div>
    </header>
  );
}
