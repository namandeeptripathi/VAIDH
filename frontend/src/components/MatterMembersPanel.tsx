"use client";

import { FormEvent, useId, useState } from "react";
import { ApiError, api } from "@/lib/api";
import { validateInvitationCreate } from "@/lib/accountFlows";
import { formatLabel } from "@/lib/format";
import type { InvitationCreateResponse, MatterMemberItem } from "@/lib/types";

interface MatterMembersPanelProps {
  matterId: string;
  members: MatterMemberItem[];
  currentUserId: string;
  canManageMembers: boolean;
  onMembersChanged: (nextMembers: MatterMemberItem[]) => void;
}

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

export function MatterMembersPanel({
  matterId,
  members,
  currentUserId,
  canManageMembers,
  onMembersChanged,
}: MatterMembersPanelProps) {
  const id = useId();
  const [invitedEmail, setInvitedEmail] = useState("");
  const [role, setRole] = useState<"editor" | "invited_reviewer">("invited_reviewer");
  const [expiresInHours, setExpiresInHours] = useState("");
  const [inviting, setInviting] = useState(false);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [createdInvite, setCreatedInvite] = useState<InvitationCreateResponse | null>(null);
  const [copiedToken, setCopiedToken] = useState(false);

  const [confirmRemoveUserId, setConfirmRemoveUserId] = useState<string | null>(null);
  const [removingUserId, setRemovingUserId] = useState<string | null>(null);
  const [memberError, setMemberError] = useState<string | null>(null);
  const [memberMessage, setMemberMessage] = useState<string | null>(null);

  async function handleInviteSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canManageMembers || inviting) return;
    setInviteError(null);
    setCreatedInvite(null);
    setCopiedToken(false);

    const validated = validateInvitationCreate({
      invitedEmail,
      role,
      expiresInHours,
    });
    if (!validated.ok) {
      setInviteError(validated.error);
      return;
    }

    setInviting(true);
    try {
      const resp = await api.createInvitation(matterId, validated.value);
      setCreatedInvite(resp);
      setInvitedEmail("");
      setExpiresInHours("");
    } catch (err) {
      setInviteError(
        err instanceof ApiError ? err.message : "Unable to create invitation.",
      );
    } finally {
      setInviting(false);
    }
  }

  async function handleCopyInviteToken() {
    if (!createdInvite) return;
    try {
      await navigator.clipboard.writeText(createdInvite.token);
      setCopiedToken(true);
    } catch {
      setInviteError("Could not copy automatically. Select and copy the token manually.");
    }
  }

  async function handleConfirmRemove(member: MatterMemberItem) {
    if (!canManageMembers || removingUserId) return;
    setMemberError(null);
    setMemberMessage(null);
    setRemovingUserId(member.user_id);

    try {
      await api.removeMatterMember(matterId, member.user_id);
      const refreshed = await api.listMatterMembers(matterId);
      onMembersChanged(refreshed);
      setConfirmRemoveUserId(null);
      setMemberMessage(`Removed ${member.full_name} from this matter.`);
    } catch (err) {
      setMemberError(
        err instanceof ApiError
          ? err.message
          : "Unable to remove member from this matter.",
      );
    } finally {
      setRemovingUserId(null);
    }
  }

  const emailId = `${id}-invite-email`;
  const roleId = `${id}-invite-role`;
  const expiryId = `${id}-invite-expiry`;

  return (
    <>
      {memberError ? (
        <div className="alert-error ws-alert" role="alert">
          {memberError}
        </div>
      ) : null}
      {memberMessage ? (
        <div className="alert-success ws-alert" role="status">
          {memberMessage}
        </div>
      ) : null}

      {members.length === 0 ? (
        <p className="muted-sm">No active members returned for this matter.</p>
      ) : (
        <div className="table-scroll">
          <table className="table ws-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Email</th>
                <th>Role</th>
                <th>Status</th>
                {canManageMembers ? <th className="ws-col-actions">Actions</th> : null}
              </tr>
            </thead>
            <tbody>
              {members.map((member) => {
                const isSelf = member.user_id === currentUserId;
                const isConfirming = confirmRemoveUserId === member.user_id;
                const isRemoving = removingUserId === member.user_id;
                return (
                  <tr key={member.user_id}>
                    <td className="ws-cell-strong">
                      {member.full_name}
                      {isSelf ? <span className="muted-sm"> (you)</span> : null}
                    </td>
                    <td className="muted-sm">{member.email}</td>
                    <td>
                      <span className="badge badge-accent">
                        {formatLabel(member.role)}
                      </span>
                    </td>
                    <td>
                      <span className={getStatusClass(member.status)}>
                        {formatLabel(member.status)}
                      </span>
                    </td>
                    {canManageMembers ? (
                      <td className="ws-col-actions">
                        {isConfirming ? (
                          <div className="row-actions ws-row-actions">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={Boolean(removingUserId)}
                              onClick={() => void handleConfirmRemove(member)}
                            >
                              {isRemoving ? "Removing..." : "Confirm remove"}
                            </button>
                            <button
                              type="button"
                              className="btn btn-subtle btn-sm"
                              disabled={Boolean(removingUserId)}
                              onClick={() => setConfirmRemoveUserId(null)}
                            >
                              Cancel
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-subtle btn-sm ws-delete-btn"
                            disabled={Boolean(removingUserId)}
                            onClick={() => {
                              setMemberError(null);
                              setMemberMessage(null);
                              setConfirmRemoveUserId(member.user_id);
                            }}
                          >
                            Remove
                          </button>
                        )}
                      </td>
                    ) : null}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {canManageMembers ? (
        <section
          aria-labelledby={`${id}-invite-heading`}
          style={{ marginTop: "1.5rem", paddingTop: "1.25rem", borderTop: "1px solid var(--border-subtle, #e2e0da)" }}
        >
          <h3 id={`${id}-invite-heading`} className="ws-panel-title" style={{ fontSize: "1rem" }}>
            Invite Member
          </h3>
          <p className="muted-sm" style={{ marginTop: "0.25rem" }}>
            Create a single-use matter invitation. Share the generated token securely out-of-band;
            it is displayed only once and is not stored in plaintext.
          </p>

          {inviteError ? (
            <div className="alert-error ws-alert" role="alert" style={{ marginTop: "0.75rem" }}>
              {inviteError}
            </div>
          ) : null}

          {createdInvite ? (
            <div className="alert-success ws-alert" role="status" style={{ marginTop: "0.75rem" }}>
              <p>
                Invitation created for <strong>{createdInvite.invited_email}</strong> as{" "}
                <strong>{formatLabel(createdInvite.role)}</strong> (expires{" "}
                {new Date(createdInvite.expires_at).toLocaleString()}).
              </p>
              <div style={{ marginTop: "0.5rem", display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
                <label htmlFor={`${id}-created-token`} className="sr-only">
                  One-time invitation token
                </label>
                <input
                  id={`${id}-created-token`}
                  type="text"
                  readOnly
                  value={createdInvite.token}
                  className="ws-input ws-input-sm"
                  style={{ flex: "1 1 240px", fontFamily: "monospace" }}
                  onFocus={(e) => e.currentTarget.select()}
                />
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => void handleCopyInviteToken()}
                >
                  {copiedToken ? "Copied" : "Copy token"}
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() => {
                    setCreatedInvite(null);
                    setCopiedToken(false);
                  }}
                >
                  Dismiss
                </button>
              </div>
              <p className="muted-sm" style={{ marginTop: "0.35rem" }}>
                This token is shown once only. It will disappear if you dismiss or refresh the page.
                Share it securely with the recipient and ask them to sign in or register with that
                exact email address at <code>/invitations/accept</code>.
              </p>
            </div>
          ) : null}

          <form
            onSubmit={handleInviteSubmit}
            aria-busy={inviting}
            style={{
              marginTop: "0.75rem",
              display: "flex",
              gap: "0.75rem",
              flexWrap: "wrap",
              alignItems: "flex-end",
            }}
          >
            <div style={{ flex: "2 1 220px" }}>
              <label htmlFor={emailId} className="muted-sm" style={{ display: "block", marginBottom: "0.25rem" }}>
                Email address
              </label>
              <input
                id={emailId}
                type="email"
                required
                disabled={inviting}
                value={invitedEmail}
                onChange={(e) => {
                  setInvitedEmail(e.target.value);
                  if (inviteError) setInviteError(null);
                }}
                placeholder="colleague@firm.example"
                className="ws-input ws-input-sm"
                style={{ width: "100%" }}
              />
            </div>

            <div style={{ flex: "1 1 160px" }}>
              <label htmlFor={roleId} className="muted-sm" style={{ display: "block", marginBottom: "0.25rem" }}>
                Role
              </label>
              <select
                id={roleId}
                disabled={inviting}
                value={role}
                onChange={(e) => setRole(e.target.value as "editor" | "invited_reviewer")}
                className="move-select"
                style={{ width: "100%" }}
              >
                <option value="invited_reviewer">Invited Reviewer</option>
                <option value="editor">Editor</option>
              </select>
            </div>

            <div style={{ flex: "0 1 140px" }}>
              <label htmlFor={expiryId} className="muted-sm" style={{ display: "block", marginBottom: "0.25rem" }}>
                Expiry (hours)
              </label>
              <input
                id={expiryId}
                type="number"
                min={1}
                max={720}
                step={1}
                disabled={inviting}
                value={expiresInHours}
                onChange={(e) => {
                  setExpiresInHours(e.target.value);
                  if (inviteError) setInviteError(null);
                }}
                placeholder="Default (48)"
                className="ws-input ws-input-sm"
                style={{ width: "100%" }}
              />
            </div>

            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={inviting}
            >
              {inviting ? "Creating..." : "Create invitation"}
            </button>
          </form>
        </section>
      ) : null}
    </>
  );
}
