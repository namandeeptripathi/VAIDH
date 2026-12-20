import assert from "node:assert/strict";
import test from "node:test";
import {
  NON_ENUMERATING_RESET_MESSAGE,
  validateInvitationAccept,
  validateInvitationCreate,
  validatePasswordResetConfirm,
  validatePasswordResetRequest,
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
