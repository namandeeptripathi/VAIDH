"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { formatLabel } from "@/lib/format";
import type { MatterSummary } from "@/lib/types";

interface MatterTableProps {
  matters: MatterSummary[];
}

function getStatusClass(status: string): string {
  const normalized = status.toLowerCase();
  if (normalized === "active" || normalized === "open") {
    return "vd-status vd-status--active";
  }
  if (normalized === "closed" || normalized === "archived") {
    return "vd-status vd-status--closed";
  }
  return "vd-status";
}

export function MatterTable({ matters }: MatterTableProps) {
  const router = useRouter();

  return (
    <div className="vd-table-surface">
      <div className="vd-table-scroll">
        <table className="vd-table" aria-label="Authorized legal matters">
          <thead>
            <tr>
              <th scope="col" className="vd-col-matter">
                Matter
              </th>
              <th scope="col" className="vd-col-ref">
                Reference
              </th>
              <th scope="col" className="vd-col-firm">
                Firm
              </th>
              <th scope="col" className="vd-col-role">
                Role
              </th>
              <th scope="col" className="vd-col-status">
                Status
              </th>
              <th scope="col" className="vd-col-action">
                <span className="sr-only">Open matter</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {matters.map((matter) => {
              const href = `/matters/${encodeURIComponent(matter.id)}`;
              return (
                <tr
                  key={matter.id}
                  className="vd-table-row"
                  onClick={(event) => {
                    const target = event.target as HTMLElement;
                    if (target.closest("a, button")) return;
                    router.push(href);
                  }}
                >
                  <td className="vd-cell-matter" data-label="Matter">
                    <Link href={href} className="vd-matter-link">
                      {matter.name}
                    </Link>
                  </td>
                  <td className="vd-cell-ref" data-label="Reference">
                    <span className="vd-ref-code">{matter.id}</span>
                  </td>
                  <td className="vd-cell-firm" data-label="Firm">
                    <span className="vd-firm-text">{matter.firm_name}</span>
                  </td>
                  <td className="vd-cell-role" data-label="Role">
                    <span className="vd-role-pill">{formatLabel(matter.role)}</span>
                  </td>
                  <td className="vd-cell-status" data-label="Status">
                    {matter.status ? (
                      <span className={getStatusClass(matter.status)}>
                        <span className="vd-status-dot" aria-hidden="true" />
                        <span>{formatLabel(matter.status)}</span>
                      </span>
                    ) : (
                      <span className="vd-muted">&mdash;</span>
                    )}
                  </td>
                  <td className="vd-cell-action">
                    <span className="vd-row-arrow" aria-hidden="true">
                      <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
                        <path
                          d="M5 12h14M13 6l6 6-6 6"
                          stroke="currentColor"
                          strokeWidth="1.7"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        />
                      </svg>
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
