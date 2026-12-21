"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { getPostAuthRoute } from "@/lib/accountFlows";
import { api } from "@/lib/api";

export default function HomePage() {
  const router = useRouter();

  useEffect(() => {
    let active = true;
    api
      .me()
      .then((user) => {
        if (active) router.replace(getPostAuthRoute(user));
      })
      .catch(() => {
        if (active) router.replace("/login");
      });
    return () => {
      active = false;
    };
  }, [router]);

  return (
    <main className="auth-container">
      <div className="panel">
        <p style={{ margin: 0, color: "#5a6573" }}>Checking session...</p>
      </div>
    </main>
  );
}
