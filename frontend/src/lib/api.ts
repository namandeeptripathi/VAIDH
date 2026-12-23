import type {
  AcceptAISuggestionResponse,
  AIActionType,
  AICaseInstructionItem,
  AIRequestItem,
  AISuggestionItem,
  BranchDetail,
  UndoAISuggestionResponse,
  BranchSummary,
  ClientCreateRequest,
  ClientSummary,
  CommentItem,
  ConflictResolutionInput,
  DemoStatusResponse,
  DocumentItem,
  DocxPreviewResponse,
  EditableDocumentDetail,
  EditableDocumentSummary,
  ExecuteMergeResponse,
  FolderItem,
  InvitationAcceptResponse,
  InvitationCreateRequest,
  InvitationCreateResponse,
  LoginResponse,
  MatterCreateRequest,
  MatterDetail,
  MatterMemberItem,
  MatterSummary,
  MemberRemoveResponse,
  MergePreviewResponse,
  MergeRecordItem,
  PasswordResetResponse,
  ReferenceItem,
  RegisterRequest,
  ReviewApprovalItem,
  ReviewCommentItem,
  ReviewRequestDetail,
  ReviewRequestItem,
  RevisionConflictInfo,
  RevisionDetail,
  RevisionSummaryItem,
  SaveRevisionResponse,
  SearchResponse,
  StructuredContent,
  UserSummary,
  WorkspaceCreateRequest,
  WorkspaceCreateResponse,
  WorkspaceListingResponse,
} from "./types";

export function resolveApiBaseUrl(
  rawUrl: string | undefined = process.env.NEXT_PUBLIC_API_BASE_URL,
  nodeEnv: string | undefined = process.env.NODE_ENV,
): string {
  const cleaned = rawUrl?.trim().replace(/\/+$/, "") ?? "";
  if (cleaned) {
    return cleaned;
  }
  if (nodeEnv === "production") {
    throw new Error(
      "NEXT_PUBLIC_API_BASE_URL must be configured for production builds.",
    );
  }
  return "http://localhost:8000";
}

export const BACKEND_API_BASE = resolveApiBaseUrl();

// Browser requests use the same-origin Next.js/Vercel proxy (`/api/v1/...`) so
// HttpOnly session cookies are stored as first-party cookies on the frontend origin.
export const API_BASE = "";

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

// Strictly in-memory session-bound CSRF token (never persisted to localStorage/sessionStorage).
let inMemoryCsrfToken: string | null = null;

export function getCsrfToken(): string | null {
  return inMemoryCsrfToken;
}

export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token && token.trim() ? token.trim() : null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly conflict?: RevisionConflictInfo;

  constructor(
    status: number,
    code: string,
    message: string,
    conflict?: RevisionConflictInfo,
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.conflict = conflict;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const isFormData = init.body instanceof FormData;
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };
  if (!isFormData && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (!SAFE_METHODS.has(method) && inMemoryCsrfToken && !headers["X-CSRF-Token"]) {
    headers["X-CSRF-Token"] = inMemoryCsrfToken;
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: "include",
    cache: "no-store",
    headers,
  });

  const respCsrf = response.headers.get("X-CSRF-Token");
  if (respCsrf) {
    setCsrfToken(respCsrf);
  }

  if (!response.ok) {
    if (response.status === 401) {
      setCsrfToken(null);
    }
    let code = `http_${response.status}`;
    let message = response.statusText || "Request failed";
    let conflict: RevisionConflictInfo | undefined;
    try {
      const data = await response.json();
      if (data?.error?.code) code = data.error.code;
      if (data?.error?.message) message = data.error.message;
      if (data?.error?.conflict) conflict = data.error.conflict as RevisionConflictInfo;
    } catch {
      // Keep fallback message.
    }
    throw new ApiError(response.status, code, message, conflict);
  }

  if (response.status === 204 || response.headers.get("content-length") === "0") {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const api = {
  async login(email: string, password: string): Promise<LoginResponse> {
    const data = await request<LoginResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    if (data.csrf_token) setCsrfToken(data.csrf_token);
    return data;
  },
  async register(payload: RegisterRequest): Promise<LoginResponse> {
    const data = await request<LoginResponse>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (data.csrf_token) setCsrfToken(data.csrf_token);
    return data;
  },
  async fetchCsrfToken(): Promise<{ csrf_token: string }> {
    const data = await request<{ csrf_token: string }>("/api/v1/auth/csrf");
    if (data.csrf_token) setCsrfToken(data.csrf_token);
    return data;
  },
  async logout(): Promise<{ status: string }> {
    try {
      return await request<{ status: string }>("/api/v1/auth/logout", {
        method: "POST",
      });
    } finally {
      setCsrfToken(null);
    }
  },
  me(): Promise<UserSummary> {
    return request<UserSummary>("/api/v1/auth/me");
  },
  demoStatus(): Promise<DemoStatusResponse> {
    return request<DemoStatusResponse>("/api/v1/auth/demo-status");
  },
  createWorkspace(payload: WorkspaceCreateRequest): Promise<WorkspaceCreateResponse> {
    return request<WorkspaceCreateResponse>("/api/v1/workspaces", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  listClients(firmId?: string): Promise<ClientSummary[]> {
    const query = firmId ? `?firm_id=${encodeURIComponent(firmId)}` : "";
    return request<ClientSummary[]>(`/api/v1/clients${query}`);
  },
  createClient(payload: ClientCreateRequest): Promise<ClientSummary> {
    return request<ClientSummary>("/api/v1/clients", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  listMatters(): Promise<MatterSummary[]> {
    return request<MatterSummary[]>("/api/v1/matters");
  },
  createMatter(payload: MatterCreateRequest): Promise<MatterDetail> {
    return request<MatterDetail>("/api/v1/matters", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  getMatter(matterId: string): Promise<MatterDetail> {
    return request<MatterDetail>(`/api/v1/matters/${encodeURIComponent(matterId)}`);
  },
  listMatterMembers(matterId: string): Promise<MatterMemberItem[]> {
    return request<MatterMemberItem[]>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/members`,
    );
  },
  listWorkspace(matterId: string, folderId: string | null): Promise<WorkspaceListingResponse> {
    const query = folderId ? `?folder_id=${encodeURIComponent(folderId)}` : "";
    return request<WorkspaceListingResponse>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/workspace${query}`,
    );
  },
  createFolder(
    matterId: string,
    name: string,
    parentId: string | null,
  ): Promise<FolderItem> {
    return request<FolderItem>(`/api/v1/matters/${encodeURIComponent(matterId)}/folders`, {
      method: "POST",
      body: JSON.stringify({ name, parent_id: parentId }),
    });
  },
  renameFolder(folderId: string, name: string): Promise<FolderItem> {
    return request<FolderItem>(`/api/v1/folders/${encodeURIComponent(folderId)}/rename`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    });
  },
  moveFolder(folderId: string, targetParentId: string | null): Promise<FolderItem> {
    return request<FolderItem>(`/api/v1/folders/${encodeURIComponent(folderId)}/move`, {
      method: "PATCH",
      body: JSON.stringify({ target_parent_id: targetParentId }),
    });
  },
  deleteFolder(folderId: string): Promise<{ status: string; folder_id: string }> {
    return request(`/api/v1/folders/${encodeURIComponent(folderId)}`, {
      method: "DELETE",
    });
  },
  uploadDocument(
    matterId: string,
    file: File,
    folderId: string | null,
  ): Promise<DocumentItem> {
    const formData = new FormData();
    formData.append("file", file);
    if (folderId) {
      formData.append("folder_id", folderId);
    }
    return request<DocumentItem>(`/api/v1/matters/${encodeURIComponent(matterId)}/documents`, {
      method: "POST",
      body: formData,
    });
  },
  renameDocument(documentId: string, displayName: string): Promise<DocumentItem> {
    return request<DocumentItem>(`/api/v1/documents/${encodeURIComponent(documentId)}/rename`, {
      method: "PATCH",
      body: JSON.stringify({ display_name: displayName }),
    });
  },
  moveDocument(documentId: string, targetFolderId: string | null): Promise<DocumentItem> {
    return request<DocumentItem>(`/api/v1/documents/${encodeURIComponent(documentId)}/move`, {
      method: "PATCH",
      body: JSON.stringify({ target_folder_id: targetFolderId }),
    });
  },
  searchMatter(matterId: string, query: string): Promise<SearchResponse> {
    return request<SearchResponse>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/search?q=${encodeURIComponent(query)}`,
    );
  },
  previewDocx(documentId: string): Promise<DocxPreviewResponse> {
    return request<DocxPreviewResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/preview`,
    );
  },
  previewUrl(documentId: string): string {
    return `${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}/preview`;
  },
  downloadUrl(documentId: string): string {
    return `${API_BASE}/api/v1/documents/${encodeURIComponent(documentId)}/download`;
  },

  // --- Milestone 3: Editable documents, immutable revisions, comments, references ---
  listEditableDocuments(matterId: string): Promise<EditableDocumentSummary[]> {
    return request<EditableDocumentSummary[]>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/editable-documents`,
    );
  },
  createEditableDocument(
    matterId: string,
    title: string,
    changeSummary = "Initial draft",
  ): Promise<EditableDocumentDetail> {
    return request<EditableDocumentDetail>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/editable-documents`,
      {
        method: "POST",
        body: JSON.stringify({ title, change_summary: changeSummary }),
      },
    );
  },
  createEditableFromSource(
    documentId: string,
    title?: string,
  ): Promise<EditableDocumentDetail> {
    return request<EditableDocumentDetail>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/editable-copy`,
      {
        method: "POST",
        body: JSON.stringify({ title: title ?? null }),
      },
    );
  },
  getEditableDocument(editableDocId: string): Promise<EditableDocumentDetail> {
    return request<EditableDocumentDetail>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}`,
    );
  },
  listRevisions(editableDocId: string): Promise<RevisionSummaryItem[]> {
    return request<RevisionSummaryItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/revisions`,
    );
  },
  getRevision(editableDocId: string, revisionId: string): Promise<RevisionDetail> {
    return request<RevisionDetail>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/revisions/${encodeURIComponent(revisionId)}`,
    );
  },
  saveRevision(
    editableDocId: string,
    payload: {
      base_revision_id: string;
      content: StructuredContent;
      change_summary: string;
      idempotency_key: string;
    },
  ): Promise<SaveRevisionResponse> {
    return request<SaveRevisionResponse>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/revisions`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  listComments(editableDocId: string): Promise<CommentItem[]> {
    return request<CommentItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/comments`,
    );
  },
  createComment(
    editableDocId: string,
    payload: { revision_id: string; block_id: string | null; body: string },
  ): Promise<CommentItem> {
    return request<CommentItem>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/comments`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  resolveComment(commentId: string): Promise<CommentItem> {
    return request<CommentItem>(
      `/api/v1/comments/${encodeURIComponent(commentId)}/resolve`,
      { method: "PATCH" },
    );
  },
  reopenComment(commentId: string): Promise<CommentItem> {
    return request<CommentItem>(
      `/api/v1/comments/${encodeURIComponent(commentId)}/reopen`,
      { method: "PATCH" },
    );
  },
  listReferences(editableDocId: string): Promise<ReferenceItem[]> {
    return request<ReferenceItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/references`,
    );
  },
  createReference(
    editableDocId: string,
    payload: {
      revision_id: string;
      block_id: string | null;
      source_document_id: string;
      source_location: string;
      note: string | null;
    },
  ): Promise<ReferenceItem> {
    return request<ReferenceItem>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/references`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  deleteReference(referenceId: string): Promise<{ status: string; reference_id: string }> {
    return request(`/api/v1/references/${encodeURIComponent(referenceId)}`, {
      method: "DELETE",
    });
  },

  // --- Milestone 4: Branching, Review Workflow, Approvals & Three-Way Merge ---
  listBranches(editableDocId: string): Promise<BranchSummary[]> {
    return request<BranchSummary[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/branches`,
    );
  },
  createBranch(
    editableDocId: string,
    payload: { name: string; base_revision_id: string },
  ): Promise<BranchDetail> {
    return request<BranchDetail>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/branches`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  getBranch(editableDocId: string, branchId: string): Promise<BranchDetail> {
    return request<BranchDetail>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/branches/${encodeURIComponent(branchId)}`,
    );
  },
  listBranchRevisions(editableDocId: string, branchId: string): Promise<RevisionSummaryItem[]> {
    return request<RevisionSummaryItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/branches/${encodeURIComponent(branchId)}/revisions`,
    );
  },
  saveBranchRevision(
    editableDocId: string,
    branchId: string,
    payload: {
      base_revision_id: string;
      content: StructuredContent;
      change_summary: string;
      idempotency_key: string;
    },
  ): Promise<SaveRevisionResponse> {
    return request<SaveRevisionResponse>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/branches/${encodeURIComponent(branchId)}/revisions`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  listReviews(editableDocId: string): Promise<ReviewRequestItem[]> {
    return request<ReviewRequestItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/reviews`,
    );
  },
  createReview(
    editableDocId: string,
    payload: {
      source_branch_id: string;
      target_branch_id?: string | null;
      summary: string;
      submit_immediately: boolean;
      idempotency_key?: string;
    },
  ): Promise<ReviewRequestItem> {
    return request<ReviewRequestItem>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/reviews`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  getReview(reviewId: string): Promise<ReviewRequestDetail> {
    return request<ReviewRequestDetail>(`/api/v1/reviews/${encodeURIComponent(reviewId)}`);
  },
  submitReview(reviewId: string): Promise<ReviewRequestItem> {
    return request<ReviewRequestItem>(
      `/api/v1/reviews/${encodeURIComponent(reviewId)}/submit`,
      { method: "POST" },
    );
  },
  addReviewComment(reviewId: string, body: string): Promise<ReviewCommentItem> {
    return request<ReviewCommentItem>(
      `/api/v1/reviews/${encodeURIComponent(reviewId)}/comments`,
      {
        method: "POST",
        body: JSON.stringify({ body }),
      },
    );
  },
  decideReview(
    reviewId: string,
    payload: {
      decision: "approved" | "changes_requested";
      note: string;
      expected_source_revision_id: string;
      expected_target_revision_id: string;
      expected_resolved_content_sha256?: string;
      idempotency_key: string;
    },
  ): Promise<ReviewApprovalItem> {
    return request<ReviewApprovalItem>(
      `/api/v1/reviews/${encodeURIComponent(reviewId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  getMergePreview(
    editableDocId: string,
    sourceBranchId: string,
    targetBranchId: string,
  ): Promise<MergePreviewResponse> {
    return request<MergePreviewResponse>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/merge-preview?source_branch_id=${encodeURIComponent(sourceBranchId)}&target_branch_id=${encodeURIComponent(targetBranchId)}`,
    );
  },
  computeResolvedMergePreview(
    editableDocId: string,
    payload: {
      source_branch_id: string;
      target_branch_id: string;
      resolutions: ConflictResolutionInput[];
    },
  ): Promise<MergePreviewResponse> {
    return request<MergePreviewResponse>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/merge-preview`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  executeMerge(
    editableDocId: string,
    payload: {
      source_branch_id: string;
      target_branch_id: string;
      review_request_id: string;
      expected_source_revision_id: string;
      expected_target_revision_id: string;
      expected_common_ancestor_revision_id: string;
      resolutions: ConflictResolutionInput[];
      change_summary: string;
      idempotency_key: string;
    },
  ): Promise<ExecuteMergeResponse> {
    return request<ExecuteMergeResponse>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/merge`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },
  listMerges(editableDocId: string): Promise<MergeRecordItem[]> {
    return request<MergeRecordItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/merges`,
    );
  },

  // Milestone 6: AI-assisted legal document intelligence
  listAIInstructions(matterId: string): Promise<AICaseInstructionItem[]> {
    return request<AICaseInstructionItem[]>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/ai/instructions`,
    );
  },
  createAIInstruction(
    matterId: string,
    payload: { title: string; body: string; source_document_id?: string | null },
  ): Promise<AICaseInstructionItem> {
    return request<AICaseInstructionItem>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/ai/instructions`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
  deleteAIInstruction(matterId: string, instructionId: string): Promise<void> {
    return request<void>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/ai/instructions/${encodeURIComponent(instructionId)}`,
      { method: "DELETE" },
    );
  },
  listAIRequests(editableDocId: string): Promise<AIRequestItem[]> {
    return request<AIRequestItem[]>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/ai/requests`,
    );
  },
  submitAIRequest(
    editableDocId: string,
    payload: {
      branch_id: string;
      base_revision_id?: string | null;
      action: AIActionType;
      selected_block_ids?: string[];
      instruction?: string | null;
      case_instruction_ids?: string[];
      source_document_ids?: string[];
      comparison_revision_id?: string | null;
      comparison_source_document_id?: string | null;
      execute_immediately?: boolean;
    },
  ): Promise<AIRequestItem> {
    return request<AIRequestItem>(
      `/api/v1/editable-documents/${encodeURIComponent(editableDocId)}/ai/requests`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
  cancelAIRequest(requestId: string): Promise<AIRequestItem> {
    return request<AIRequestItem>(
      `/api/v1/ai/requests/${encodeURIComponent(requestId)}/cancel`,
      { method: "POST" },
    );
  },
  retryAIRequest(requestId: string): Promise<AIRequestItem> {
    return request<AIRequestItem>(
      `/api/v1/ai/requests/${encodeURIComponent(requestId)}/retry`,
      { method: "POST" },
    );
  },
  deliverAIReply(
    requestId: string,
    payload: {
      attempt_id?: string | null;
      delivery_idempotency_key?: string | null;
      proposed_text?: string | null;
      simulate_error_code?: string | null;
      simulate_error_message?: string | null;
    },
  ): Promise<{ request: AIRequestItem; suggestion: AISuggestionItem | null; replayed: boolean; reason: string }> {
    return request(
      `/api/v1/ai/requests/${encodeURIComponent(requestId)}/deliver`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
  acceptAISuggestion(
    suggestionId: string,
    payload: { accept_idempotency_key?: string; change_summary?: string } = {},
  ): Promise<AcceptAISuggestionResponse> {
    return request<AcceptAISuggestionResponse>(
      `/api/v1/ai/suggestions/${encodeURIComponent(suggestionId)}/accept`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
  rejectAISuggestion(suggestionId: string, reason?: string): Promise<AISuggestionItem> {
    return request<AISuggestionItem>(
      `/api/v1/ai/suggestions/${encodeURIComponent(suggestionId)}/reject`,
      { method: "POST", body: JSON.stringify({ reason }) },
    );
  },
  undoAISuggestion(suggestionId: string): Promise<UndoAISuggestionResponse> {
    return request<UndoAISuggestionResponse>(
      `/api/v1/ai/suggestions/${encodeURIComponent(suggestionId)}/undo`,
      { method: "POST", body: JSON.stringify({}) },
    );
  },
  requestPasswordReset(email: string): Promise<PasswordResetResponse> {
    return request<PasswordResetResponse>("/api/v1/auth/password-reset/request", {
      method: "POST",
      body: JSON.stringify({ email }),
    });
  },
  confirmPasswordReset(
    token: string,
    newPassword: string,
  ): Promise<PasswordResetResponse> {
    return request<PasswordResetResponse>("/api/v1/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    });
  },
  createInvitation(
    matterId: string,
    payload: InvitationCreateRequest,
  ): Promise<InvitationCreateResponse> {
    return request<InvitationCreateResponse>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/invitations`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
  acceptInvitation(token: string): Promise<InvitationAcceptResponse> {
    return request<InvitationAcceptResponse>("/api/v1/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ token }),
    });
  },
  removeMatterMember(
    matterId: string,
    targetUserId: string,
  ): Promise<MemberRemoveResponse> {
    return request<MemberRemoveResponse>(
      `/api/v1/matters/${encodeURIComponent(matterId)}/members/${encodeURIComponent(targetUserId)}`,
      { method: "DELETE" },
    );
  },
};
