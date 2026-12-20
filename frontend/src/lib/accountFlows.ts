import type { InvitationCreateRequest, InvitationRole } from "./types.ts";

export const NON_ENUMERATING_RESET_MESSAGE =
  "If an eligible account exists, password reset instructions have been queued.";

export const PASSWORD_RESET_MIN_LENGTH = 12;
export const PASSWORD_RESET_TOKEN_MIN_LENGTH = 16;
export const INVITATION_TOKEN_MIN_LENGTH = 16;
export const INVITATION_TTL_MIN_HOURS = 1;
export const INVITATION_TTL_MAX_HOURS = 720;

export type ValidationResult<T> =
  | { ok: true; value: T }
  | { ok: false; error: string };

function isBasicEmail(value: string): boolean {
  const trimmed = value.trim();
  if (trimmed.length < 3 || trimmed.length > 255) return false;
  const atIndex = trimmed.indexOf("@");
  return atIndex > 0 && atIndex < trimmed.length - 1 && !/\s/.test(trimmed);
}

export function validatePasswordResetRequest(
  email: string,
): ValidationResult<{ email: string }> {
  const normalized = email.trim().toLowerCase();
  if (!isBasicEmail(normalized)) {
    return { ok: false, error: "Enter a valid work email address." };
  }
  return { ok: true, value: { email: normalized } };
}

export function validatePasswordResetConfirm(params: {
  token: string;
  newPassword: string;
  confirmPassword: string;
}): ValidationResult<{ token: string; newPassword: string }> {
  const token = params.token.trim();
  if (token.length < PASSWORD_RESET_TOKEN_MIN_LENGTH || token.length > 255) {
    return {
      ok: false,
      error: `Reset token must be between ${PASSWORD_RESET_TOKEN_MIN_LENGTH} and 255 characters.`,
    };
  }
  if (
    params.newPassword.length < PASSWORD_RESET_MIN_LENGTH ||
    params.newPassword.length > 255
  ) {
    return {
      ok: false,
      error: `New password must be between ${PASSWORD_RESET_MIN_LENGTH} and 255 characters.`,
    };
  }
  if (params.newPassword !== params.confirmPassword) {
    return { ok: false, error: "Passwords do not match." };
  }
  return { ok: true, value: { token, newPassword: params.newPassword } };
}

export function validateInvitationCreate(params: {
  invitedEmail: string;
  role: string;
  expiresInHours: string;
}): ValidationResult<InvitationCreateRequest> {
  const invitedEmail = params.invitedEmail.trim().toLowerCase();
  if (!isBasicEmail(invitedEmail)) {
    return { ok: false, error: "Enter a valid email address to invite." };
  }
  if (params.role !== "editor" && params.role !== "invited_reviewer") {
    return { ok: false, error: "Select a valid invitation role." };
  }

  const trimmedHours = params.expiresInHours.trim();
  let expiresInHours: number | null = null;
  if (trimmedHours.length > 0) {
    const parsed = Number(trimmedHours);
    if (
      !Number.isInteger(parsed) ||
      parsed < INVITATION_TTL_MIN_HOURS ||
      parsed > INVITATION_TTL_MAX_HOURS
    ) {
      return {
        ok: false,
        error: `Expiry must be a whole number of hours between ${INVITATION_TTL_MIN_HOURS} and ${INVITATION_TTL_MAX_HOURS}.`,
      };
    }
    expiresInHours = parsed;
  }

  return {
    ok: true,
    value: {
      invited_email: invitedEmail,
      role: params.role as InvitationRole,
      expires_in_hours: expiresInHours,
    },
  };
}

export function validateInvitationAccept(
  token: string,
): ValidationResult<{ token: string }> {
  const trimmed = token.trim();
  if (trimmed.length < INVITATION_TOKEN_MIN_LENGTH || trimmed.length > 256) {
    return {
      ok: false,
      error: `Invitation token must be between ${INVITATION_TOKEN_MIN_LENGTH} and 256 characters.`,
    };
  }
  return { ok: true, value: { token: trimmed } };
}
