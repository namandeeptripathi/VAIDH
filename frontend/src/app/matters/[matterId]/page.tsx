"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { DocumentWorkspace } from "@/components/DocumentWorkspace";
import { EditableDocumentsPanel } from "@/components/EditableDocumentsPanel";
import { StatusPanel } from "@/components/StatusPanel";
import { ApiError, api } from "@/lib/api";
import type { MatterDetail, MatterMemberItem, UserSummary } from "@/lib/types";

export default function MatterDetailPage() {
  const params = useParams<{ matterId: string }>();
  const router = useRouter();
  const matterId = params.matterId;

  const [user, setUser] = useState<UserSummary | null>(null);
  const [matter, setMatter] = useState<MatterDetail | null>(null);
  const [members, setMembers] = useState<MatterMemberItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const currentUser = await api.me();
        if (!active) return;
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

  return (
    <>
      {user && <AppHeader user={user} />}
      <main className="container">
        <Link href="/dashboard" className="back-link">
          &larr; Back to matters
        </Link>

        {loading && (
          <StatusPanel title="Loading matter" message="Verifying access permissions..." />
        )}

        {!loading && error && (
          <StatusPanel title="Access unavailable" message={error} tone="error" />
        )}

        {!loading && !error && matter && (
          <>
            <section className="panel" style={{ marginBottom: "1.25rem" }}>
              <h1 className="page-title">{matter.name}</h1>
              <p className="page-subtitle" style={{ marginBottom: "0.75rem" }}>
                {matter.description || "Authorized legal matter workspace."}
              </p>

              <div className="detail-grid">
                <div>
                  <div className="detail-label">Firm</div>
                  <div className="detail-value">
                    {matter.firm_name} ({matter.firm_id})
                  </div>
                </div>
                <div>
                  <div className="detail-label">Matter ID</div>
                  <div className="detail-value">{matter.id}</div>
                </div>
                <div>
                  <div className="detail-label">Your Role</div>
                  <div className="detail-value">
                    <span className="badge">{matter.role}</span>
                  </div>
                </div>
                <div>
                  <div className="detail-label">Status</div>
                  <div className="detail-value" style={{ textTransform: "capitalize" }}>
                    {matter.status}
                  </div>
                </div>
              </div>

              <div>
                <div className="detail-label">Granted Permissions</div>
                <div className="permission-list">
                  {matter.permissions.map((perm) => (
                    <span key={perm} className="badge">
                      {perm}
                    </span>
                  ))}
                </div>
              </div>
            </section>

            <EditableDocumentsPanel
              matterId={matter.id}
              canEdit={matter.permissions.includes("matter.edit")}
            />

            <DocumentWorkspace
              matterId={matter.id}
              canModify={matter.permissions.includes("matter.upload")}
              canEdit={matter.permissions.includes("matter.edit")}
            />

            <section className="panel">
              <h2 style={{ margin: "0 0 0.75rem", fontSize: "1.1rem" }}>Active Matter Members</h2>
              <table className="table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Email</th>
                    <th>Role</th>
                  </tr>
                </thead>
                <tbody>
                  {members.map((member) => (
                    <tr key={member.user_id}>
                      <td>{member.full_name}</td>
                      <td>{member.email}</td>
                      <td>
                        <span className="badge">{member.role}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          </>
        )}
      </main>
    </>
  );
}
