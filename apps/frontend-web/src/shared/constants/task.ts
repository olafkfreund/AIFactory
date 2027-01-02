/**
 * Task-related constants
 * Includes status, categories, complexity, priority, and execution phases
 */

import type { ReviewReason } from '../types/task';

// ============================================
// Task Status (Kanban columns)
// ============================================

// Task status columns in Kanban board order
export const TASK_STATUS_COLUMNS = [
  'backlog',
  'in_progress',
  'ai_review',
  'human_review',
  'done'
] as const;

// Human-readable status labels
export const TASK_STATUS_LABELS: Record<string, string> = {
  backlog: 'Backlog',
  in_progress: 'In Progress',
  ai_review: 'AI Review',
  human_review: 'Human Review',
  done: 'Done',
  copilot_running: 'Copilot Running',
  copilot_pr_opened: 'Copilot PR Opened',
};

// Review-reason badges. A Record over the full ReviewReason union, so adding a
// reason without a badge is a type error rather than a silent "QA Issues"
// label in whichever component still switched on the old set (Factory#2586).
export const REVIEW_REASON_BADGES: Record<
  ReviewReason,
  { label: string; labelKey: string; variant: 'success' | 'destructive' | 'warning' | 'default' }
> = {
  completed: { label: 'Completed', labelKey: 'reviewReason.completed', variant: 'success' },
  errors: { label: 'Has Errors', labelKey: 'reviewReason.hasErrors', variant: 'destructive' },
  qa_rejected: { label: 'QA Issues', labelKey: 'reviewReason.qaIssues', variant: 'warning' },
  plan_review: { label: 'Approve Plan', labelKey: 'reviewReason.approvePlan', variant: 'warning' },
  needs_input: { label: 'Needs input', labelKey: 'reviewReason.needsInput', variant: 'warning' },
  approval_rejected: { label: 'Approval rejected', labelKey: 'reviewReason.approvalRejected', variant: 'warning' },
  awaiting_merge: { label: 'PR Open', labelKey: 'reviewReason.prOpen', variant: 'default' },
  pr_closed: { label: 'PR Closed', labelKey: 'reviewReason.prClosed', variant: 'warning' },
  no_work: { label: 'No Work Produced', labelKey: 'reviewReason.noWork', variant: 'destructive' },
  handback_refused: { label: 'TFactory refused', labelKey: 'reviewReason.handbackRefused', variant: 'destructive' },
  handed_to_tfactory: { label: 'Sent to TFactory', labelKey: 'reviewReason.handedToTfactory', variant: 'default' },
  review_stalled: { label: 'Review stalled', labelKey: 'reviewReason.reviewStalled', variant: 'warning' },
  branch_push_failed: { label: 'Push failed', labelKey: 'reviewReason.branchPushFailed', variant: 'destructive' },
};

// The badge for a reason, or null for one this build does not know. Runtime
// values are cast at the IPC/WebSocket boundary, so a newer backend can send a
// reason outside the union; that must omit the badge, never crash a render.
export function reviewReasonBadge(
  reason: ReviewReason | null | undefined,
): (typeof REVIEW_REASON_BADGES)[ReviewReason] | null {
  if (!reason || !Object.hasOwn(REVIEW_REASON_BADGES, reason)) return null;
  return REVIEW_REASON_BADGES[reason];
}

export function showsMergeReview(reason: ReviewReason | null | undefined): boolean {
  // handback_refused: TFactory did not accept the fix, so there is nothing to merge (#2341).
  // review_stalled: the peer review never ran, so there is no review to act on (#2343).
  // handed_to_tfactory: AIFactory built nothing (#2497).
  return (
    reason !== 'plan_review' &&
    reason !== 'needs_input' &&
    reason !== 'approval_rejected' &&
    reason !== 'handback_refused' &&
    reason !== 'handed_to_tfactory' &&
    reason !== 'review_stalled'
  );
}

// Reasons whose reviewDetail sentence the task header shows.
export const REVIEW_REASONS_WITH_DETAIL: ReadonlySet<ReviewReason> = new Set([
  'handback_refused',
  'review_stalled',
  'branch_push_failed', // #2666
  'handed_to_tfactory', // set when TFactory already had the spec (#2497)
  'errors', // a damaged task control file (#2376)
]);

// Reasons the merger writes once a task's PR state is known. The PR, not the
// subtask count, is authoritative for these (Factory#2586).
export const PR_STATE_REVIEW_REASONS: ReadonlySet<ReviewReason> = new Set([
  'awaiting_merge',
  'pr_closed',
  'no_work',
]);

// Status colors for UI
export const TASK_STATUS_COLORS: Record<string, string> = {
  backlog: 'bg-muted text-muted-foreground',
  in_progress: 'bg-info/10 text-info',
  ai_review: 'bg-warning/10 text-warning',
  human_review: 'bg-warning/10 text-warning',
  done: 'bg-success/10 text-success',
  copilot_running: 'bg-warning/10 text-warning',
  copilot_pr_opened: 'bg-info/10 text-info',
};

// ============================================
// Subtask Status
// ============================================

export const SUBTASK_STATUS_COLORS: Record<string, string> = {
  pending: 'bg-muted',
  in_progress: 'bg-info',
  completed: 'bg-success',
  failed: 'bg-destructive'
};

// ============================================
// Execution Phases
// ============================================

// Execution phase labels
export const EXECUTION_PHASE_LABELS: Record<string, string> = {
  idle: 'Idle',
  spec_creation: 'Planning',  // Spec creation phase (creating implementation plan)
  planning: 'Planning',
  plan_review: 'Plan Review',
  coding: 'Coding',
  qa_review: 'AI Review',
  qa_fixing: 'Fixing Issues',
  complete: 'Complete',
  failed: 'Failed'
};

// Execution phase colors (for progress bars and indicators)
export const EXECUTION_PHASE_COLORS: Record<string, string> = {
  idle: 'bg-muted text-muted-foreground',
  spec_creation: 'bg-warning text-warning-foreground',
  planning: 'bg-warning text-warning-foreground',
  plan_review: 'bg-warning text-warning-foreground',
  coding: 'bg-info text-info-foreground',
  qa_review: 'bg-info text-info-foreground',
  qa_fixing: 'bg-warning text-warning-foreground',
  complete: 'bg-success text-success-foreground',
  failed: 'bg-destructive text-destructive-foreground'
};

// Execution phase badge colors (outline style)
export const EXECUTION_PHASE_BADGE_COLORS: Record<string, string> = {
  idle: 'bg-muted/50 text-muted-foreground border-muted',
  spec_creation: 'bg-warning/10 text-warning border-warning/30',
  planning: 'bg-warning/10 text-warning border-warning/30',
  plan_review: 'bg-warning/10 text-warning border-warning/30',
  coding: 'bg-info/10 text-info border-info/30',
  qa_review: 'bg-info/10 text-info border-info/30',
  qa_fixing: 'bg-warning/10 text-warning border-warning/30',
  complete: 'bg-success/10 text-success border-success/30',
  failed: 'bg-destructive/10 text-destructive border-destructive/30'
};

// Execution phase progress weights (for overall progress calculation)
export const EXECUTION_PHASE_WEIGHTS: Record<string, { start: number; end: number }> = {
  idle: { start: 0, end: 0 },
  spec_creation: { start: 0, end: 15 },  // Spec creation phase (0-15%)
  planning: { start: 0, end: 15 },
  plan_review: { start: 15, end: 20 },  // Paused for human plan approval
  coding: { start: 20, end: 80 },
  qa_review: { start: 80, end: 95 },
  qa_fixing: { start: 80, end: 95 },  // Same range as qa_review, cycles back
  complete: { start: 100, end: 100 },
  failed: { start: 0, end: 0 }
};

// ============================================
// Task Categories
// ============================================

export const TASK_CATEGORY_LABELS: Record<string, string> = {
  feature: 'Feature',
  bug_fix: 'Bug Fix',
  refactoring: 'Refactoring',
  documentation: 'Docs',
  security: 'Security',
  performance: 'Performance',
  ui_ux: 'UI/UX',
  infrastructure: 'Infrastructure',
  testing: 'Testing'
};

export const TASK_CATEGORY_COLORS: Record<string, string> = {
  feature: 'bg-primary/10 text-primary border-primary/30',
  bug_fix: 'bg-destructive/10 text-destructive border-destructive/30',
  refactoring: 'bg-info/10 text-info border-info/30',
  documentation: 'bg-warning/10 text-warning border-warning/30',
  security: 'bg-destructive/10 text-destructive border-destructive/30',
  performance: 'bg-info/10 text-info border-info/30',
  ui_ux: 'bg-info/10 text-info border-info/30',
  infrastructure: 'bg-muted text-muted-foreground border-border',
  testing: 'bg-success/10 text-success border-success/30'
};

// ============================================
// Task Complexity
// ============================================

export const TASK_COMPLEXITY_LABELS: Record<string, string> = {
  trivial: 'Trivial',
  small: 'Small',
  medium: 'Medium',
  large: 'Large',
  complex: 'Complex'
};

export const TASK_COMPLEXITY_COLORS: Record<string, string> = {
  trivial: 'bg-success/10 text-success',
  small: 'bg-info/10 text-info',
  medium: 'bg-warning/10 text-warning',
  large: 'bg-warning/10 text-warning',
  complex: 'bg-destructive/10 text-destructive'
};

// ============================================
// Task Impact
// ============================================

export const TASK_IMPACT_LABELS: Record<string, string> = {
  low: 'Low Impact',
  medium: 'Medium Impact',
  high: 'High Impact',
  critical: 'Critical Impact'
};

export const TASK_IMPACT_COLORS: Record<string, string> = {
  low: 'bg-muted text-muted-foreground',
  medium: 'bg-info/10 text-info',
  high: 'bg-warning/10 text-warning',
  critical: 'bg-destructive/10 text-destructive'
};

// ============================================
// Task Priority
// ============================================

export const TASK_PRIORITY_LABELS: Record<string, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  urgent: 'Urgent'
};

export const TASK_PRIORITY_COLORS: Record<string, string> = {
  low: 'bg-muted text-muted-foreground',
  medium: 'bg-info/10 text-info',
  high: 'bg-warning/10 text-warning',
  urgent: 'bg-destructive/10 text-destructive'
};

// ============================================
// Image/Attachment Constants
// ============================================

// Maximum image file size (10 MB)
export const MAX_IMAGE_SIZE = 10 * 1024 * 1024;

// Maximum number of images per task
export const MAX_IMAGES_PER_TASK = 10;

// Maximum number of referenced files per task
export const MAX_REFERENCED_FILES = 20;

// Allowed image MIME types
export const ALLOWED_IMAGE_TYPES = [
  'image/png',
  'image/jpeg',
  'image/jpg',
  'image/gif',
  'image/webp',
  'image/svg+xml'
] as const;

// Allowed image file extensions (for display)
export const ALLOWED_IMAGE_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg'] as const;

// Human-readable allowed types for error messages
export const ALLOWED_IMAGE_TYPES_DISPLAY = 'PNG, JPEG, GIF, WebP, SVG';

// Attachments directory name within spec folder
export const ATTACHMENTS_DIR = 'attachments';
