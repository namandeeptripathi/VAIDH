import assert from "node:assert/strict";
import test from "node:test";
import {
  NON_ENUMERATING_RESET_MESSAGE,
  canCreateClientsOrMatters,
  createLatestRequestGuard,
  formatInvitationAcceptError,
  getMatterCreationFirms,
  getPostAuthRoute,
  resolveSafePostAuthPath,
  userNeedsOnboarding,
  validateClientCreate,
  validateInvitationAccept,
  validateInvitationCreate,
  validateMatterCreate,
  validatePasswordResetConfirm,
  validatePasswordResetRequest,
  validatePasswordStrength,
  validateRegistration,
  validateWorkspaceCreate,
} from "../src/lib/accountFlows.ts";

test("password reset request validates and normalizes email", () => {
  const ok = validatePasswordResetRequest("  Maya@MehtaRao.EXAMPLE  ");
  assert.deepEqual(ok, { ok: true, value: { email: "maya@mehtarao.example" } });

  const bad1 = validatePasswordResetRequest("not-an-email");
  assert.equal(bad1.ok, false);
  const bad2 = validatePasswordResetRequest("a @b.com");
  assert.equal(bad2.ok, false);
  assert.match(NON_ENUMERATING_RESET_MESSAGE, /If an eligible account exists/i);
});

test("password reset confirm validates token length, password length, and confirmation match", () => {
  const validToken = "a".repeat(32);
  const ok = validatePasswordResetConfirm({
    token: `  ${validToken}  `,
    newPassword: "strong-new-password-123",
    confirmPassword: "strong-new-password-123",
  });
  assert.deepEqual(ok, {
    ok: true,
    value: { token: validToken, newPassword: "strong-new-password-123" },
  });

  const shortToken = validatePasswordResetConfirm({
    token: "short",
    newPassword: "strong-new-password-123",
    confirmPassword: "strong-new-password-123",
  });
  assert.equal(shortToken.ok, false);

  const shortPass = validatePasswordResetConfirm({
    token: validToken,
    newPassword: "short",
    confirmPassword: "short",
  });
  assert.equal(shortPass.ok, false);

  const mismatch = validatePasswordResetConfirm({
    token: validToken,
    newPassword: "strong-new-password-123",
    confirmPassword: "different-password-456",
  });
  assert.equal(mismatch.ok, false);

  for (const weak of [
    "            ",
    "123456789012",
    "abcdefghijkl",
    "maya@mehtarao.example",
  ]) {
    const res = validatePasswordResetConfirm({
      token: validToken,
      newPassword: weak,
      confirmPassword: weak,
      email: "maya@mehtarao.example",
    });
    assert.equal(res.ok, false, `Expected weak reset password to fail: ${JSON.stringify(weak)}`);
  }
});

test("invitation create validates email, role, and optional expires_in_hours bounds", () => {
  const defaultExpiry = validateInvitationCreate({
    invitedEmail: "Guest@Example.COM",
    role: "invited_reviewer",
    expiresInHours: "",
  });
  assert.deepEqual(defaultExpiry, {
    ok: true,
    value: {
      invited_email: "guest@example.com",
      role: "invited_reviewer",
      expires_in_hours: null,
    },
  });

  const customExpiry = validateInvitationCreate({
    invitedEmail: "editor@firm.example",
    role: "editor",
    expiresInHours: "72",
  });
  assert.deepEqual(customExpiry, {
    ok: true,
    value: {
      invited_email: "editor@firm.example",
      role: "editor",
      expires_in_hours: 72,
    },
  });

  assert.equal(
    validateInvitationCreate({
      invitedEmail: "bad",
      role: "editor",
      expiresInHours: "",
    }).ok,
    false,
  );
  assert.equal(
    validateInvitationCreate({
      invitedEmail: "partner@firm.example",
      role: "partner",
      expiresInHours: "",
    }).ok,
    false,
  );
  assert.equal(
    validateInvitationCreate({
      invitedEmail: "editor@firm.example",
      role: "editor",
      expiresInHours: "0",
    }).ok,
    false,
  );
  assert.equal(
    validateInvitationCreate({
      invitedEmail: "editor@firm.example",
      role: "editor",
      expiresInHours: "721",
    }).ok,
    false,
  );
  assert.equal(
    validateInvitationCreate({
      invitedEmail: "editor@firm.example",
      role: "editor",
      expiresInHours: "12.5",
    }).ok,
    false,
  );
});

test("invitation accept validates token length bounds", () => {
  const valid = "t".repeat(24);
  assert.deepEqual(validateInvitationAccept(` ${valid} `), {
    ok: true,
    value: { token: valid },
  });
  assert.equal(validateInvitationAccept("too-short").ok, false);
  assert.equal(validateInvitationAccept("x".repeat(257)).ok, false);
});

test("registration validates full name, email, password strength, and confirmation", () => {
  const ok = validateRegistration({
    fullName: "  Ananya   Sharma  ",
    email: "  Ananya@Firm.EXAMPLE  ",
    password: "StrongPassword123",
    confirmPassword: "StrongPassword123",
  });
  assert.deepEqual(ok, {
    ok: true,
    value: {
      full_name: "Ananya Sharma",
      email: "ananya@firm.example",
      password: "StrongPassword123",
      password_confirm: "StrongPassword123",
    },
  });

  assert.equal(
    validateRegistration({
      fullName: "A",
      email: "ananya@firm.example",
      password: "StrongPassword123",
      confirmPassword: "StrongPassword123",
    }).ok,
    false,
  );
  assert.equal(
    validateRegistration({
      fullName: "Ananya",
      email: "invalid-email",
      password: "StrongPassword123",
      confirmPassword: "StrongPassword123",
    }).ok,
    false,
  );
  assert.equal(
    validateRegistration({
      fullName: "Ananya",
      email: "ananya@firm.example",
      password: "StrongPassword123",
      confirmPassword: "DifferentPassword456",
    }).ok,
    false,
  );
  assert.notEqual(validatePasswordStrength("short1"), null);
  assert.notEqual(validatePasswordStrength("allletterspassword"), null);
  assert.notEqual(validatePasswordStrength("12345678901234"), null);
  assert.equal(validatePasswordStrength("ValidPassphrase12"), null);
});

test("workspace creation validation and post-auth onboarding routing", () => {
  assert.deepEqual(validateWorkspaceCreate({ name: "  Sharma   &  Co  " }), {
    ok: true,
    value: { name: "Sharma & Co" },
  });
  assert.equal(validateWorkspaceCreate({ name: "A" }).ok, false);

  assert.equal(userNeedsOnboarding({ firms: [], needs_onboarding: true }), true);
  assert.equal(userNeedsOnboarding({ firms: [] }), true);
  assert.equal(
    userNeedsOnboarding({ firms: [{ id: "f1", name: "Firm", role: "partner" }], needs_onboarding: false }),
    false,
  );
  assert.equal(getPostAuthRoute({ firms: [] }), "/onboarding");
  assert.equal(
    getPostAuthRoute({ firms: [{ id: "f1", name: "Firm", role: "partner" }] }),
    "/dashboard",
  );
});

test("client and matter creation validation normalizes and rejects invalid input", () => {
  assert.deepEqual(validateClientCreate({ name: "  Deccan   Holdings  ", firmId: "firm-1" }), {
    ok: true,
    value: { name: "Deccan Holdings", firm_id: "firm-1" },
  });
  assert.equal(validateClientCreate({ name: "X" }).ok, false);

  assert.deepEqual(
    validateMatterCreate({
      name: "  Master   Services Agreement ",
      reference: "msa-2026-01",
      clientId: "CLIENT-1",
      description: "  Initial draft  ",
      status: "open",
      firmId: "firm-1",
    }),
    {
      ok: true,
      value: {
        name: "Master Services Agreement",
        reference: "MSA-2026-01",
        client_id: "CLIENT-1",
        description: "Initial draft",
        status: "open",
        firm_id: "firm-1",
      },
    },
  );
  assert.equal(
    validateMatterCreate({
      name: "Valid Matter",
      reference: "",
      clientId: "",
      description: "",
      status: "active",
    }).ok,
    false,
  );
  assert.equal(
    validateMatterCreate({
      name: "Valid Matter",
      reference: "bad ref!",
      clientId: "CLIENT-1",
      description: "",
      status: "active",
    }).ok,
    false,
  );
});

test("role gating allows partners and editors to create clients/matters and blocks invited reviewers", () => {
  assert.equal(canCreateClientsOrMatters(null), false);
  assert.equal(canCreateClientsOrMatters({ firms: [] }), false);
  assert.equal(
    canCreateClientsOrMatters({
      firms: [{ id: "FIRM-A", name: "Mehta & Rao", role: "invited_reviewer" }],
    }),
    false,
  );
  assert.equal(
    canCreateClientsOrMatters({
      firms: [{ id: "FIRM-A", name: "Mehta & Rao", role: "editor" }],
    }),
    true,
  );
  assert.equal(
    canCreateClientsOrMatters({
      firms: [{ id: "FIRM-A", name: "Mehta & Rao", role: "partner" }],
    }),
    true,
  );
  assert.deepEqual(
    getMatterCreationFirms({
      firms: [
        { id: "F1", name: "Reviewer Firm", role: "invited_reviewer" },
        { id: "F2", name: "Editor Firm", role: "editor" },
        { id: "F3", name: "Partner Firm", role: "partner" },
      ],
    }).map((f) => f.id),
    ["F2", "F3"],
  );
});

test("createLatestRequestGuard invalidates stale requests on firm change or unmount", () => {
  const guard = createLatestRequestGuard();
  const first = guard.begin();
  assert.equal(guard.isCurrent(first), true);

  // Switching firms supersedes the earlier in-flight request.
  const second = guard.begin();
  assert.equal(guard.isCurrent(first), false);
  assert.equal(guard.isCurrent(second), true);

  // Unmounting cancels all pending requests.
  guard.cancel();
  assert.equal(guard.isCurrent(first), false);
  assert.equal(guard.isCurrent(second), false);
});

test("resolveSafePostAuthPath only permits fixed internal post-auth paths", () => {
  assert.equal(resolveSafePostAuthPath("/invitations/accept"), "/invitations/accept");
  assert.equal(resolveSafePostAuthPath(" /dashboard "), "/dashboard");
  assert.equal(resolveSafePostAuthPath("/invitations/accept?token=secret"), null);
  assert.equal(resolveSafePostAuthPath("https://evil.example"), null);
  assert.equal(resolveSafePostAuthPath("//evil.example"), null);
  assert.equal(resolveSafePostAuthPath("/unknown"), null);
});

test("getPostAuthRoute sends onboarding users to /invitations/accept only when requested safely", () => {
  assert.equal(getPostAuthRoute({ firms: [], needs_onboarding: true }), "/onboarding");
  assert.equal(
    getPostAuthRoute({ firms: [], needs_onboarding: true }, "/invitations/accept"),
    "/invitations/accept",
  );
  assert.equal(
    getPostAuthRoute({ firms: [], needs_onboarding: true }, "https://evil.example"),
    "/onboarding",
  );
});

test("formatInvitationAcceptError renders actionable messages by status", () => {
  assert.match(formatInvitationAcceptError(404, "Not found"), /not found/i);
  assert.match(formatInvitationAcceptError(410, "Expired"), /expired/i);
  assert.match(
    formatInvitationAcceptError(409, "Invitation has already been used."),
    /already been used/i,
  );
  assert.match(
    formatInvitationAcceptError(409, "User is already an active member of this matter."),
    /already an active member/i,
  );
  assert.match(
    formatInvitationAcceptError(403, "This invitation cannot be accepted with the signed-in account."),
    /exact invited email/i,
  );
});
