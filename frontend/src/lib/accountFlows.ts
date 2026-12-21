import type {
  InvitationCreateRequest,
  InvitationRole,
  RegisterRequest,
  UserSummary,
  WorkspaceCreateRequest,
} from "./types.ts";

export const NON_ENUMERATING_RESET_MESSAGE =
  "If an eligible account exists, password reset instructions have been queued.";

export const PASSWORD_MIN_LENGTH = 12;
export const PASSWORD_RESET_MIN_LENGTH = 12;
export const PASSWORD_RESET_TOKEN_MIN_LENGTH = 16;
export const INVITATION_TOKEN_MIN_LENGTH = 16;
export const INVITATION_TTL_MIN_HOURS = 1;
export const INVITATION_TTL_MAX_HOURS = 720;

export type ValidationResult<T> =
  | { ok: true; value: T }
  | { ok: false; error: string };

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

function isBasicEmail(value: string): boolean {
  const trimmed = value.trim();
  return trimmed.length >= 3 && trimmed.length <= 255 && EMAIL_RE.test(trimmed);
}

export function validatePasswordStrength(
  password: string,
  email?: string,
): string | null {
  if (password.length < PASSWORD_MIN_LENGTH) {
    return `Password must be at least ${PASSWORD_MIN_LENGTH} characters long.`;
  }
  if (password.length > 255) {
    return "Password must be at most 255 characters long.";
  }
  if (!password.trim()) {
    return "Password cannot be blank or whitespace only.";
  }
  if (!/[A-Za-z]/.test(password)) {
    return "Password must include at least one letter.";
  }
  if (!/[0-9]/.test(password)) {
    return "Password must include at least one number.";
  }
  if (email && password.trim().toLowerCase() === email.trim().toLowerCase()) {
    return "Password cannot be the same as your email address.";
  }
  return null;
}

export function validateRegistration(params: {
  fullName: string;
  email: string;
  password: string;
  confirmPassword: string;
}): ValidationResult<RegisterRequest> {
  const fullName = params.fullName.trim().replace(/\s+/g, " ");
  if (fullName.length < 2 || fullName.length > 255) {
    return {
      ok: false,
      error: "Full name must be between 2 and 255 characters.",
    };
  }
  const email = params.email.trim().toLowerCase();
  if (!isBasicEmail(email)) {
    return { ok: false, error: "Enter a valid work email address." };
  }
  const pwError = validatePasswordStrength(params.password, email);
  if (pwError) {
    return { ok: false, error: pwError };
  }
  if (params.password !== params.confirmPassword) {
    return { ok: false, error: "Passwords do not match." };
  }
  return {
    ok: true,
    value: {
      full_name: fullName,
      email,
      password: params.password,
      password_confirm: params.confirmPassword,
    },
  };
}

export function validateWorkspaceCreate(params: {
  name: string;
}): ValidationResult<WorkspaceCreateRequest> {
  const name = params.name.trim().replace(/\s+/g, " ");
  if (name.length < 2 || name.length > 255) {
    return {
      ok: false,
      error: "Workspace name must be between 2 and 255 characters.",
    };
  }
  return { ok: true, value: { name } };
}

export function userNeedsOnboarding(user: Pick<UserSummary, "firms" | "needs_onboarding">): boolean {
  if (typeof user.needs_onboarding === "boolean") {
    return user.needs_onboarding;
  }
  return user.firms.length === 0;
}

export function getPostAuthRoute(user: Pick<UserSummary, "firms" | "needs_onboarding">): string {
  return userNeedsOnboarding(user) ? "/onboarding" : "/dashboard";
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
