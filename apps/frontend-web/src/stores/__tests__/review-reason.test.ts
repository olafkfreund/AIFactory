import { describe, expect, it } from 'vitest';
import { isIncompleteHumanReview } from '../task-store';
import {
  REVIEW_REASON_BADGES,
  REVIEW_REASONS_WITH_DETAIL,
  reviewReasonBadge,
  showsMergeReview,
} from '../../shared/constants';
import type { ReviewReason, Task } from '../../shared/types';

// Factory#2586: the merger records a task's PR state as a review reason.
function reviewTask(reviewReason: ReviewReason): Task {
  return { status: 'human_review', reviewReason, subtasks: [] } as unknown as Task;
}

describe('isIncompleteHumanReview', () => {
  it.each<ReviewReason>(['awaiting_merge', 'pr_closed', 'no_work'])(
    'defers to the PR state for %s instead of advising a resume',
    (reason) => {
      expect(isIncompleteHumanReview(reviewTask(reason))).toBe(false);
    },
  );

  it('still flags a crashed build with no completed subtasks', () => {
    expect(isIncompleteHumanReview(reviewTask('errors'))).toBe(true);
  });

  it('keeps a question pause out of recovery', () => {
    expect(isIncompleteHumanReview(reviewTask('needs_input'))).toBe(false);
  });
});

describe('merge review visibility', () => {
  it('hides merge actions while input is pending or approval was rejected', () => {
    expect(showsMergeReview('needs_input')).toBe(false);
    expect(showsMergeReview('approval_rejected')).toBe(false);
    expect(showsMergeReview('completed')).toBe(true);
  });

  // #2341: TFactory did not accept the fix, so there is nothing to merge.
  it('hides merge actions and shows a destructive badge for a refused handback', () => {
    expect(showsMergeReview('handback_refused')).toBe(false);
    expect(reviewReasonBadge('handback_refused')).toMatchObject({
      label: 'TFactory refused',
      variant: 'destructive',
    });
  });

  // #2343: a stalled peer review is a state to look at, not a merge to review.
  it('hides merge actions and shows a warning badge for a stalled review', () => {
    expect(showsMergeReview('review_stalled')).toBe(false);
    expect(reviewReasonBadge('review_stalled')).toMatchObject({
      label: 'Review stalled',
      variant: 'warning',
    });
  });
});

describe('a failed push (#2666)', () => {
  it('shows why, and keeps Create pull request, which delivers the kept branch', () => {
    expect(showsMergeReview('branch_push_failed')).toBe(true);
    expect(REVIEW_REASONS_WITH_DETAIL.has('branch_push_failed')).toBe(true);
    expect(reviewReasonBadge('branch_push_failed')).toMatchObject({
      label: 'Push failed',
      variant: 'destructive',
    });
  });
});

describe('REVIEW_REASON_BADGES', () => {
  it('never labels a PR-state reason as QA Issues', () => {
    for (const reason of ['awaiting_merge', 'pr_closed', 'no_work'] as const) {
      expect(REVIEW_REASON_BADGES[reason].label).not.toBe('QA Issues');
    }
  });
});

describe('reviewReasonBadge', () => {
  it('returns null for a reason this build does not know', () => {
    // Runtime data is cast at the IPC boundary; a newer backend can send this.
    expect(reviewReasonBadge('from_the_future' as ReviewReason)).toBeNull();
    expect(reviewReasonBadge(undefined)).toBeNull();
  });

  it('returns the badge for a known reason', () => {
    expect(reviewReasonBadge('awaiting_merge')?.label).toBe('PR Open');
    expect(reviewReasonBadge('needs_input')?.label).toBe('Needs input');
  });
});
