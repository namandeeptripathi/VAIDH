"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  CreateClientModal,
  CreateMatterModal,
} from "@/components/MatterAndClientModals";
import { MatterTable } from "@/components/MatterTable";
import { getMatterCreationFirms } from "@/lib/accountFlows";
import { formatLabel } from "@/lib/format";
import type {
  ClientSummary,
  MatterDetail,
  MatterSummary,
  UserSummary,
} from "@/lib/types";

interface MattersSectionProps {
  matters: MatterSummary[];
  user?: UserSummary | null;
  onMattersUpdated?: () => Promise<void> | void;
  eyebrow?: string;
  heading?: string;
  headingId?: string;
}

export function MattersSection({
  matters,
  user,
  onMattersUpdated,
  eyebrow,
  heading,
  headingId = "matters-heading",
}: MattersSectionProps) {
  const router = useRouter();
  const [searchQuery, setSearchQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [showClientModal, setShowClientModal] = useState(false);
  const [showMatterModal, setShowMatterModal] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const eligibleFirms = useMemo(
    () => getMatterCreationFirms(user),
    [user],
  );
  const canCreate = eligibleFirms.length > 0;

  const availableRoles = useMemo(() => {
    const unique = new Set<string>();
    for (const matter of matters) {
      if (matter.role) unique.add(matter.role);
    }
    return Array.from(unique).sort((a, b) => a.localeCompare(b));
  }, [matters]);

  const availableStatuses = useMemo(() => {
    const unique = new Set<string>();
    for (const matter of matters) {
      if (matter.status) unique.add(matter.status.toLowerCase());
    }
    return Array.from(unique).sort((a, b) => a.localeCompare(b));
  }, [matters]);

  const filteredMatters = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return matters.filter((matter) => {
      const matchesRole = roleFilter === "all" || matter.role === roleFilter;
      if (!matchesRole) return false;
      const matchesStatus =
        statusFilter === "all" || matter.status?.toLowerCase() === statusFilter;
      if (!matchesStatus) return false;
      if (!q) return true;
      return (
        matter.name.toLowerCase().includes(q) ||
        matter.id.toLowerCase().includes(q) ||
        matter.firm_name.toLowerCase().includes(q)
      );
    });
  }, [matters, searchQuery, roleFilter, statusFilter]);

  const hasActiveFilters =
    searchQuery.trim().length > 0 || roleFilter !== "all" || statusFilter !== "all";

  function handleResetFilters() {
    setSearchQuery("");
    setRoleFilter("all");
    setStatusFilter("all");
  }

  function handleClientCreated(client: ClientSummary) {
    setShowClientModal(false);
    setNotice(`Client "${client.name}" added to ${client.firm_name}.`);
  }

  async function handleMatterCreated(matter: MatterDetail) {
    setShowMatterModal(false);
    await onMattersUpdated?.();
    router.push(`/matters/${encodeURIComponent(matter.id)}`);
  }

  const actionButtons = canCreate ? (
    <div className="vd-matters-actions">
      <button
        type="button"
        className="vd-secondary-btn"
        onClick={() => {
          setNotice(null);
          setShowClientModal(true);
        }}
      >
        + New Client
      </button>
      <button
        type="button"
        className="vd-btn-primary vd-btn-compact"
        onClick={() => {
          setNotice(null);
          setShowMatterModal(true);
        }}
      >
        <span aria-hidden="true" className="vd-btn-gold-bar" />
        <span>+ New Matter</span>
      </button>
    </div>
  ) : null;

  return (
    <section
      className="vd-matters-section"
      aria-labelledby={heading ? headingId : undefined}
      aria-label={heading ? undefined : "Authorized matters"}
    >
      {heading ? (
        <div className="vd-matters-header">
          <div className="vd-matters-heading-group">
            {eyebrow && (
              <p className="vd-eyebrow vd-eyebrow--compact">
                <span className="vd-eyebrow-rule" aria-hidden="true" />
                {eyebrow}
              </p>
            )}
            <div className="vd-matters-title-row">
              <h2 id={headingId} className="vd-section-title">
                {heading}
              </h2>
              <span className="vd-section-count">
                {matters.length === 0
                  ? "0 assigned"
                  : hasActiveFilters
                    ? `${filteredMatters.length} of ${matters.length}`
                    : `${matters.length} total`}
              </span>
            </div>
          </div>
          {actionButtons}
        </div>
      ) : (
        actionButtons && <div className="vd-matters-actions-bar">{actionButtons}</div>
      )}

      {notice && (
        <div className="alert-success" role="status">
          {notice}
        </div>
      )}

      {matters.length > 0 && (
        <div className="vd-toolbar" role="search" aria-label="Filter matters">
          <div className="vd-search-field">
            <svg
              className="vd-search-icon"
              width="15"
              height="15"
              viewBox="0 0 20 20"
              fill="none"
              aria-hidden="true"
            >
              <circle cx="9" cy="9" r="6" stroke="currentColor" strokeWidth="1.5" />
              <path
                d="M13.5 13.5L17 17"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
            </svg>
            <input
              type="search"
              className="vd-search-input"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search by matter name, reference, or firm..."
              aria-label="Search matters by name, reference, or firm"
            />
            {searchQuery && (
              <button
                type="button"
                className="vd-search-clear"
                onClick={() => setSearchQuery("")}
                aria-label="Clear search"
              >
                &times;
              </button>
            )}
          </div>

          <div className="vd-filter-group">
            {availableStatuses.length > 1 && (
              <div className="vd-select-wrap">
                <select
                  className="vd-filter-select"
                  aria-label="Filter by matter status"
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                >
                  <option value="all">All statuses</option>
                  {availableStatuses.map((status) => (
                    <option key={status} value={status}>
                      {formatLabel(status)}
                    </option>
                  ))}
                </select>
                <svg
                  className="vd-select-chevron"
                  width="14"
                  height="14"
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
              </div>
            )}

            {availableRoles.length > 1 && (
              <div className="vd-role-filters" role="group" aria-label="Filter by role">
                <button
                  type="button"
                  className={`vd-filter-chip${roleFilter === "all" ? " is-active" : ""}`}
                  aria-pressed={roleFilter === "all"}
                  onClick={() => setRoleFilter("all")}
                >
                  All roles
                </button>
                {availableRoles.map((role) => (
                  <button
                    key={role}
                    type="button"
                    className={`vd-filter-chip${roleFilter === role ? " is-active" : ""}`}
                    aria-pressed={roleFilter === role}
                    onClick={() => setRoleFilter(role)}
                  >
                    {formatLabel(role)}
                  </button>
                ))}
              </div>
            )}

            {hasActiveFilters && (
              <button
                type="button"
                className="vd-reset-btn"
                onClick={handleResetFilters}
              >
                Reset
              </button>
            )}
          </div>
        </div>
      )}

      {matters.length === 0 ? (
        <div className="vd-empty-state">
          <div className="vd-empty-icon" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
              <path
                d="M3 7a1.5 1.5 0 011.5-1.5H9l2 2h8.5A1.5 1.5 0 0121 9v8.5a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 17.5V7z"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinejoin="round"
              />
            </svg>
          </div>
          {canCreate ? (
            <>
              <h3 className="vd-empty-title">No matters yet</h3>
              <p className="vd-empty-message">
                Add a client and create your first legal matter to upload encrypted
                documents, draft revisions, and invite your team.
              </p>
              <div className="vd-empty-actions">
                <button
                  type="button"
                  className="vd-btn-primary"
                  onClick={() => setShowMatterModal(true)}
                >
                  <span aria-hidden="true" className="vd-btn-gold-bar" />
                  <span>Create Matter</span>
                </button>
                <button
                  type="button"
                  className="vd-secondary-btn"
                  onClick={() => setShowClientModal(true)}
                >
                  Add Client
                </button>
              </div>
            </>
          ) : (
            <>
              <h3 className="vd-empty-title">No matters available</h3>
              <p className="vd-empty-message">
                You do not currently have access to any matters. Contact your firm
                administrator if you expect an assignment here.
              </p>
            </>
          )}
        </div>
      ) : filteredMatters.length === 0 ? (
        <div className="vd-empty-state">
          <div className="vd-empty-icon" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
              <circle cx="11" cy="11" r="7" stroke="currentColor" strokeWidth="1.5" />
              <path
                d="M16.5 16.5L21 21"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
            </svg>
          </div>
          <h3 className="vd-empty-title">No matching matters</h3>
          <p className="vd-empty-message">
            No authorized matters match your current search or filter criteria.
          </p>
          <button
            type="button"
            className="vd-secondary-btn"
            onClick={handleResetFilters}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <MatterTable matters={filteredMatters} />
      )}

      {showClientModal && (
        <CreateClientModal
          eligibleFirms={eligibleFirms}
          onClose={() => setShowClientModal(false)}
          onCreated={handleClientCreated}
        />
      )}

      {showMatterModal && (
        <CreateMatterModal
          eligibleFirms={eligibleFirms}
          onClose={() => setShowMatterModal(false)}
          onCreated={handleMatterCreated}
          onClientCreated={(client) =>
            setNotice(`Client "${client.name}" added to ${client.firm_name}.`)
          }
        />
      )}
    </section>
  );
}
