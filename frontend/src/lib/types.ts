export interface FirmSummary {
  id: string;
  name: string;
  role: string;
}

export interface UserSummary {
  id: string;
  email: string;
  full_name: string;
  firms: FirmSummary[];
  needs_onboarding?: boolean;
}

export interface LoginResponse {
  user: UserSummary;
  csrf_token?: string | null;
}

export interface RegisterRequest {
  full_name: string;
  email: string;
  password: string;
  password_confirm: string;
}

export interface WorkspaceCreateRequest {
  name: string;
}

export interface WorkspaceCreateResponse {
  firm: FirmSummary;
  user: UserSummary;
}

export interface PasswordResetResponse {
  status: string;
  message: string;
}

export interface DemoAccountInfo {
  name: string;
  email: string;
  role: string;
  firm_name: string;
}

export interface DemoStatusResponse {
  demo_mode_enabled: boolean;
  accounts: DemoAccountInfo[];
}

export type InvitationRole = "editor" | "invited_reviewer";

export interface InvitationCreateRequest {
  invited_email: string;
  role: InvitationRole;
  expires_in_hours?: number | null;
}

export interface InvitationCreateResponse {
  id: string;
  firm_id: string;
  matter_id: string;
  invited_email: string;
  role: string;
  expires_at: string;
  token: string;
}

export interface InvitationAcceptResponse {
  status: string;
  firm_id: string;
  firm_name?: string | null;
  matter_id: string;
  matter_name?: string | null;
  role: string;
}

export interface MemberRemoveResponse {
  status: string;
  matter_id: string;
  user_id: string;
}

export interface ClientSummary {
  id: string;
  firm_id: string;
  firm_name: string;
  name: string;
  created_at: string;
}

export interface ClientCreateRequest {
  name: string;
  firm_id?: string | null;
}

export interface MatterCreateRequest {
  name: string;
  reference?: string | null;
  client_id: string;
  description?: string;
  status?: "active" | "open";
  firm_id?: string | null;
}

export interface MatterSummary {
  id: string;
  name: string;
  firm_id: string;
  firm_name: string;
  status: string;
  role: string;
}

export interface MatterDetail {
  id: string;
  name: string;
  description: string;
  firm_id: string;
  firm_name: string;
  client_name: string | null;
  status: string;
  role: string;
  permissions: string[];
}

export interface MatterMemberItem {
  user_id: string;
  full_name: string;
  email: string;
  role: string;
  status: string;
}

export interface BreadcrumbItem {
  id: string;
  name: string;
}

export interface FolderItem {
  id: string;
  matter_id: string;
  parent_id: string | null;
  name: string;
  created_at: string;
  updated_at: string;
}

export interface DocumentItem {
  id: string;
  matter_id: string;
  folder_id: string | null;
  original_filename: string;
  display_name: string;
  detected_file_type: string;
  detected_mime_type: string;
  size_bytes: number;
  sha256_checksum: string;
  status: string;
  source_id: string | null;
  source_revision: number | null;
  replaces_source_revision: number | null;
  extraction_status: string;
  encryption_algorithm: string;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceListingResponse {
  matter_id: string;
  current_folder_id: string | null;
  breadcrumbs: BreadcrumbItem[];
  folders: FolderItem[];
  documents: DocumentItem[];
  all_folders: FolderItem[];
}

export interface SearchResultItem {
  document_id: string;
  matter_id: string;
  matter_name: string;
  folder_id: string | null;
  display_name: string;
  detected_file_type: string;
  status: string;
  source_id: string | null;
  source_revision: number | null;
  extraction_status: string;
  match_in: string;
  snippet: string | null;
}

export interface SearchResponse {
  query: string;
  results: SearchResultItem[];
  unindexed_count: number;
  truncated?: boolean;
}

export interface DocxRun {
  text: string;
  bold: boolean;
  italic: boolean;
}

export interface DocxBlock {
  kind: "heading" | "paragraph" | "bullet_item" | "numbered_item" | "table";
  level: number | null;
  text: string;
  runs?: DocxRun[];
  rows?: string[][];
}

export interface DocxPreviewResponse {
  document_id: string;
  display_name: string;
  detected_file_type: string;
  blocks: DocxBlock[];
}

export type EditorBlockKind = "heading" | "paragraph" | "bullet_item" | "numbered_item";

export interface EditorTextRun {
  text: string;
  bold: boolean;
  italic: boolean;
}

export interface EditorBlock {
  block_id: string;
  kind: EditorBlockKind;
  level: number | null;
  text: string;
  runs?: EditorTextRun[] | null;
}

export interface StructuredContent {
  blocks: EditorBlock[];
}

export interface RevisionConflictInfo {
  base_revision_id: string;
  current_revision_id: string | null;
  current_revision_number: number;
  current_author_id: string | null;
  current_author_name: string | null;
  current_updated_at: string | null;
}

export interface RevisionSummaryItem {
  id: string;
  editable_document_id: string;
  revision_number: number;
  parent_revision_id: string | null;
  author_id: string | null;
  author_name: string | null;
  change_summary: string;
  content_sha256: string;
  block_count: number;
  encryption_algorithm: string;
  is_current: boolean;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface RevisionDetail extends RevisionSummaryItem {
  content: StructuredContent;
}

export interface SaveRevisionResponse {
  revision: RevisionDetail;
  replayed: boolean;
}

export interface EditableDocumentSummary {
  id: string;
  matter_id: string;
  source_document_id: string | null;
  source_display_name: string | null;
  source_revision: number | null;
  title: string;
  status: string;
  current_revision_id: string | null;
  current_revision_number: number;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface EditableDocumentDetail extends EditableDocumentSummary {
  current_revision: RevisionDetail | null;
  permissions: {
    can_read: boolean;
    can_edit: boolean;
    can_comment: boolean;
    can_branch?: boolean;
    can_request_review?: boolean;
    can_approve?: boolean;
    can_merge?: boolean;
  };
}

export interface CommentItem {
  id: string;
  editable_document_id: string;
  revision_id: string;
  revision_number: number | null;
  block_id: string | null;
  author_id: string | null;
  author_name: string | null;
  body: string;
  status: "open" | "resolved";
  resolved_by: string | null;
  resolved_at: string | null;
  anchor_present_in_current: boolean;
  created_at: string;
  updated_at: string;
}

export interface ReferenceItem {
  id: string;
  editable_document_id: string;
  revision_id: string;
  revision_number: number | null;
  block_id: string | null;
  source_document_id: string;
  source_display_name: string;
  source_file_type: string;
  source_status: string;
  source_id: string | null;
  source_revision: number | null;
  source_location: string;
  note: string | null;
  created_by: string | null;
  created_by_name: string | null;
  created_at: string;
}

// --- Milestone 4: Branching, Review Workflow, Approvals & Three-Way Merge ---

export interface BranchSummary {
  id: string;
  editable_document_id: string;
  name: string;
  is_default: boolean;
  base_revision_id: string;
  base_revision_number: number | null;
  head_revision_id: string;
  head_revision_number: number;
  status: "active" | "merged" | "archived" | string;
  created_by: string | null;
  created_by_name: string | null;
  created_at: string;
  updated_at: string;
}

export interface BranchDetail extends BranchSummary {
  head_revision: RevisionDetail;
}

export interface ReviewCommentItem {
  id: string;
  review_request_id: string;
  revision_id: string;
  revision_number: number | null;
  author_id: string | null;
  author_name: string | null;
  body: string;
  created_at: string;
}

export interface ReviewApprovalItem {
  id: string;
  review_request_id: string;
  source_revision_id: string;
  source_revision_number: number | null;
  target_revision_id: string;
  target_revision_number: number | null;
  resolved_content_sha256?: string | null;
  decision: "approved" | "changes_requested";
  reviewer_id: string | null;
  reviewer_name: string | null;
  note: string | null;
  is_stale: boolean;
  created_at: string;
}

export interface ReviewRequestItem {
  id: string;
  editable_document_id: string;
  source_branch_id: string;
  source_branch_name: string;
  target_branch_id: string;
  target_branch_name: string;
  source_revision_id: string;
  source_revision_number: number | null;
  target_revision_id: string;
  target_revision_number: number | null;
  status:
    | "draft"
    | "submitted_for_review"
    | "changes_requested"
    | "approved"
    | "merged"
    | "superseded"
    | string;
  is_stale: boolean;
  target_changed: boolean;
  requested_by: string | null;
  requested_by_name: string | null;
  summary: string;
  submitted_at: string | null;
  decided_by: string | null;
  decided_by_name: string | null;
  decided_at: string | null;
  merged_revision_id: string | null;
  comment_count: number;
  approval_count: number;
  created_at: string;
  updated_at: string;
}

export interface ReviewRequestDetail extends ReviewRequestItem {
  comments: ReviewCommentItem[];
  approvals: ReviewApprovalItem[];
}

export interface MergeConflictItem {
  conflict_id: string;
  kind: "same_block_edit" | "delete_vs_edit" | "reorder_conflict";
  block_id: string | null;
  message: string;
  base_block?: EditorBlock | null;
  source_block?: EditorBlock | null;
  target_block?: EditorBlock | null;
  base_order?: string[] | null;
  source_order?: string[] | null;
  target_order?: string[] | null;
}

export interface ConcurrentInsertionItem {
  anchor_block_id: string | null;
  target_block_ids: string[];
  source_block_ids: string[];
  ordered_block_ids: string[];
}

export interface ReorderInfoItem {
  side: "source" | "target";
  block_ids: string[];
}

export interface MergePreviewResponse {
  editable_document_id: string;
  source_branch_id: string;
  source_branch_name: string;
  source_revision_id: string;
  source_revision_number: number;
  target_branch_id: string;
  target_branch_name: string;
  target_revision_id: string;
  target_revision_number: number;
  status: "clean" | "conflicts" | "missing_ancestor" | "ambiguous_ancestor";
  common_ancestor_revision_id: string | null;
  common_ancestor_revision_number: number | null;
  ambiguous_ancestor_ids: string[];
  merged_content: StructuredContent | null;
  merged_content_sha256?: string | null;
  conflicts: MergeConflictItem[];
  concurrent_insertions: ConcurrentInsertionItem[];
  reordered: ReorderInfoItem[];
  auto_merged_block_ids: string[];
  eligible_review_request_id: string | null;
  has_valid_approval: boolean;
}

export type ResolutionChoice = "use_source" | "use_target" | "keep_base" | "custom" | "delete";

export interface ConflictResolutionInput {
  conflict_id: string;
  choice: ResolutionChoice;
  custom_block?: EditorBlock | null;
  custom_order?: string[] | null;
  reason?: string;
}

export interface MergeRecordItem {
  id: string;
  editable_document_id: string;
  source_branch_id: string;
  target_branch_id: string;
  review_request_id: string;
  approval_id: string;
  common_ancestor_revision_id: string;
  source_revision_id: string;
  target_revision_id: string;
  merged_revision_id: string;
  merged_by: string | null;
  merged_by_name: string | null;
  conflict_count: number;
  resolution_sha256?: string | null;
  resolutions: Array<Record<string, unknown>>;
  created_at: string;
}

export interface ExecuteMergeResponse {
  merge_record: MergeRecordItem;
  merged_revision: RevisionDetail;
  replayed: boolean;
}

// ---------------------------------------------------------------------------
// Milestone 6: AI-assisted legal document intelligence
// ---------------------------------------------------------------------------

export type AIActionType =
  | "rewrite_text"
  | "summarize_document"
  | "identify_issues"
  | "compare_versions";

export interface AICaseInstructionItem {
  id: string;
  matter_id: string;
  source_document_id: string | null;
  source_revision: number | null;
  title: string;
  body: string;
  version: number;
  status: string;
  content_sha256: string;
  created_by: string | null;
  updated_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface AIAttemptItem {
  id: string;
  attempt_number: number;
  provider_id: string;
  prompt_name: string;
  prompt_version: string;
  prompt_sha256: string;
  status: string;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface AISuggestionItem {
  id: string;
  ai_request_id: string;
  attempt_id: string;
  editable_document_id: string;
  branch_id: string;
  base_revision_id: string;
  action: AIActionType;
  uncertainty_level: string;
  prompt_version: string;
  provider_id: string;
  evidence_links: Array<Record<string, unknown>>;
  context_changed: boolean;
  is_stale: boolean;
  stale_reason: string | null;
  decision: string;
  decided_by: string | null;
  decided_at: string | null;
  applied_revision_id: string | null;
  undo_revision_id: string | null;
  result: Record<string, unknown>;
  warnings: string[];
  created_at: string;
  updated_at: string;
}

export interface AIRequestItem {
  id: string;
  matter_id: string;
  editable_document_id: string;
  branch_id: string;
  base_revision_id: string;
  action: AIActionType;
  status: string;
  requested_by: string | null;
  active_attempt_number: number;
  active_attempt_id: string | null;
  selected_block_ids: string[];
  context_changed: boolean;
  is_stale: boolean;
  error_code: string | null;
  error_message: string | null;
  attempts: AIAttemptItem[];
  suggestions: AISuggestionItem[];
  created_at: string;
  updated_at: string;
}

export interface AcceptAISuggestionResponse {
  suggestion: AISuggestionItem;
  revision_id: string;
  revision_number: number;
  replayed: boolean;
}

export interface UndoAISuggestionResponse {
  suggestion: AISuggestionItem;
  undo_revision_id: string;
  undo_revision_number: number;
  replayed: boolean;
}
