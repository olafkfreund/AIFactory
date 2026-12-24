/**
 * PlanReviewSection Component
 *
 * Displays a banner when a task is waiting for human approval of the implementation plan.
 * This is shown when status is 'human_review' and reviewReason is 'plan_review',
 * and for any task the content scan holds (#2447).
 */

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '../ui/button';
import { Loader2, CheckCircle2, ClipboardCheck, FileText, Play, ExternalLink, ShieldAlert } from 'lucide-react';
import type { Task, ImplementationPlan } from '../../shared/types';
import { get, post } from '../../lib/api-client';
import { getAuthToken } from '../../lib/auth';

/** What the content scan found, as `GET /tasks/{id}` says it. The text is untrusted. */
export interface ScanHold {
  findings: { pattern: string; file: string }[];
  digest: string | null;
}

/**
 * The scan hold of a task, read fresh: the task list does not carry it, and a
 * status event can arrive before the list is loaded again. 'unknown' until read.
 * `reload` reads again and returns the answer, or undefined if the read failed.
 */
function useScanHold(task: Task) {
  const key = `${task.id}|${task.status}|${task.reviewReason ?? ''}`;
  const latest = useRef(key);
  const [read, setRead] = useState<{ key: string; hold: ScanHold | null } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);

  const reload = useCallback(async () => {
    latest.current = key;
    setFailedKey(null);
    const response = await get<{ scanHold?: ScanHold | null }>(`/tasks/${task.id}`);
    if (latest.current !== key) return undefined; // an older task or status
    if (!response.success) {
      setFailedKey(key);
      return undefined;
    }
    const hold = response.data?.scanHold ?? null;
    setRead({ key, hold });
    return hold;
  }, [task.id, key]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const scanHold: ScanHold | null | 'unknown' = read?.key === key ? read.hold : 'unknown';
  return { scanHold, readFailed: failedKey === key, reload };
}

/** Whether the task page shows the approval section. */
function showsPlanReview(task: Task, scanHold: ScanHold | null | 'unknown'): boolean {
  if (scanHold && scanHold !== 'unknown') return true;
  const reason: string | undefined = task.reviewReason; // injection_scan is not a ReviewReason
  return task.status === 'human_review' && (reason === 'plan_review' || reason === 'injection_scan');
}

interface PlanReviewSectionProps {
  task: Task;
  /** Optional plan data - used to check if plan was already approved */
  plan?: ImplementationPlan | null;
  onApproved?: () => void;
  onResume?: () => void;
  /** Rendered above the section, only when the section is shown. */
  before?: ReactNode;
}

/** Renders nothing unless the task waits for plan approval or the scan holds it. */
export function PlanReviewSection({ before, ...props }: PlanReviewSectionProps) {
  const hold = useScanHold(props.task);
  if (!showsPlanReview(props.task, hold.scanHold)) return null;
  return (
    <>
      {before}
      <PlanReviewCard key={props.task.id} {...props} {...hold} />
    </>
  );
}

function PlanReviewCard({
  task,
  plan,
  onApproved,
  onResume,
  scanHold,
  readFailed,
  reload,
}: Omit<PlanReviewSectionProps, 'before'> & ReturnType<typeof useScanHold>) {
  const [isApproving, setIsApproving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [outcome, setOutcome] = useState<'assigned' | 'unassigned' | 'notStarted' | null>(null);

  // Check if plan was already approved but coding didn't start
  const isAlreadyApproved = plan?.planStatus === 'approved';

  const hold = scanHold === 'unknown' ? null : scanHold;
  // The server takes an approval only in these states; elsewhere Recover comes first.
  const reason: string | undefined = task.reviewReason;
  const inReview = !reason || reason === 'plan_review' || reason === 'injection_scan';
  const canApprove = scanHold !== 'unknown' && !readFailed && inReview && (hold ? hold.digest !== null : reason !== 'injection_scan');

  const handleViewPlanHtml = async () => {
    try {
      // Fetch HTML with authentication
      const token = getAuthToken();
      console.log('[PlanReview] Fetching plan HTML for task:', task.id);
      const response = await fetch(`/api/tasks/${task.id}/plan-html`, {
        headers: {
          'Authorization': `Bearer ${token}`,
        },
      });

      console.log('[PlanReview] Response status:', response.status, response.statusText);

      if (!response.ok) {
        let errorMsg = 'Failed to load plan HTML';
        try {
          const error = await response.json();
          errorMsg = error.detail || errorMsg;
        } catch {
          errorMsg = `${response.status} ${response.statusText}`;
        }
        console.error('[PlanReview] Error loading plan:', errorMsg);
        setError(errorMsg);
        return;
      }

      // Get HTML content
      const html = await response.text();
      console.log('[PlanReview] Received HTML, length:', html.length);

      // Create blob and open in new tab
      const blob = new Blob([html], { type: 'text/html' });
      const blobUrl = URL.createObjectURL(blob);
      const newWindow = window.open(blobUrl, '_blank');

      if (!newWindow) {
        console.error('[PlanReview] Failed to open new window - popup blocked?');
        setError('Failed to open new window. Please allow popups for this site.');
        URL.revokeObjectURL(blobUrl);
        return;
      }

      // Clean up blob URL after window loads
      newWindow.addEventListener('load', () => {
        console.log('[PlanReview] Plan HTML loaded successfully');
        URL.revokeObjectURL(blobUrl);
      });
    } catch (err) {
      console.error('[PlanReview] Exception:', err);
      setError(err instanceof Error ? err.message : 'Failed to open plan');
    }
  };

  const handleApprovePlan = async () => {
    console.log('[PlanReview] Approve button clicked, taskId:', task.id);
    setIsApproving(true);
    setError(null);

    try {
      // No warning is shown: read again, so one written since is seen first.
      if (!hold) {
        const fresh = await reload();
        if (fresh !== null) {
          if (fresh) setError('The content scan now holds this task. Read the findings, then approve.');
          return;
        }
      }
      console.log('[PlanReview] Calling approve-plan API...');
      const response = await post(`/tasks/${task.id}/approve-plan`, {
        auto_restart: true,
        // Approves exactly the warning shown below; the server refuses a newer one.
        ...(hold ? { scan_digest: hold.digest } : {}),
      });
      console.log('[PlanReview] API response:', response);

      if (response.success) {
        console.log('[PlanReview] Plan approved successfully!');
        // The server body is the result itself (api-client passes it through).
        const body = response as {
          autoRestarted?: boolean;
          delegated?: boolean;
          copilotAssigned?: boolean;
        };
        if (body.delegated) setOutcome(body.copilotAssigned ? 'assigned' : 'unassigned');
        else setOutcome(body.autoRestarted === false ? 'notStarted' : null);
        setSuccess(true);
        onApproved?.();
      } else {
        console.error('[PlanReview] API returned error:', response.error);
        setError(response.error || 'Failed to approve plan');
        await reload(); // the warning may have changed: show the current one
      }
    } catch (err) {
      console.error('[PlanReview] Exception caught:', err);
      setError(err instanceof Error ? err.message : 'Failed to approve plan');
    } finally {
      setIsApproving(false);
    }
  };

  // Show success message after approval
  if (success) {
    return (
      <div className="p-4 border-l-4 border-green-500 bg-green-50 dark:bg-green-900/20 rounded-r-lg">
        <div className="flex items-center gap-2 text-green-700 dark:text-green-300">
          <CheckCircle2 className="h-5 w-5" />
          <span className="font-medium">
            {outcome === 'assigned'
              ? 'Plan approved! Delegated to the provider agent.'
              : outcome === 'unassigned'
                ? 'Plan approved, but no agent was assigned. Check the issue.'
                : outcome === 'notStarted'
                  ? 'Plan approved, but coding did not start. Press Start.'
                  : 'Plan approved! Coding phase starting...'}
          </span>
        </div>
      </div>
    );
  }

  // Handle case where plan was approved but coding never started (inconsistent state)
  if (isAlreadyApproved) {
    return (
      <div className="p-4 border-l-4 border-orange-500 bg-orange-50 dark:bg-orange-900/20 rounded-r-lg space-y-3">
        <div className="flex items-start gap-3">
          <CheckCircle2 className="h-5 w-5 text-orange-600 dark:text-orange-400 mt-0.5 shrink-0" />
          <div className="flex-1">
            <h3 className="font-semibold text-orange-800 dark:text-orange-200">
              Plan Already Approved
            </h3>
            <p className="text-sm text-orange-700 dark:text-orange-300 mt-1">
              This plan was approved but the coding phase didn't start automatically.
              Click Resume to continue implementation.
            </p>
          </div>
        </div>

        {error && (
          <div className="text-sm text-red-600 dark:text-red-400 bg-red-50 dark:bg-red-900/20 px-3 py-2 rounded pl-8">
            {error}
          </div>
        )}

        <div className="flex gap-2 pl-8">
          <Button
            onClick={onResume}
            disabled={isApproving}
            className="bg-orange-600 hover:bg-orange-700 text-white"
          >
            <Play className="mr-2 h-4 w-4" />
            Resume Coding
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="p-4 border-l-4 border-yellow-500 bg-yellow-50 dark:bg-yellow-900/20 rounded-r-lg space-y-3">
      <div className="flex items-start gap-3">
        <ClipboardCheck className="h-5 w-5 text-yellow-600 dark:text-yellow-400 mt-0.5 shrink-0" />
        <div className="flex-1">
          <h3 className="font-semibold text-yellow-800 dark:text-yellow-200">
            {hold ? 'Held by the Content Scan' : 'Plan Review Required'}
          </h3>
          <p className="text-sm text-yellow-700 dark:text-yellow-300 mt-1">
            {hold
              ? "The scan found likely prompt injection. It reads the task spec and the repository's top-level Markdown files: open the files listed here before you approve."
              : 'The implementation plan has been created and requires your approval before coding begins. Review the plan in the Subtasks tab or check the implementation_plan.json file.'}
          </p>
        </div>
      </div>

      {/* Quick info about the plan */}
      {task.subtasks.length > 0 && (
        <div className="flex items-center gap-2 text-sm text-yellow-700 dark:text-yellow-300 pl-8">
          <FileText className="h-4 w-4" />
          <span>{task.subtasks.length} subtasks planned</span>
        </div>
      )}

      {hold && (
        <div className="text-sm text-yellow-800 dark:text-yellow-200 pl-8">
          {hold.findings.length > 0 ? (
            <ul aria-label="Content scan findings" className="list-disc pl-4 space-y-1">
              {/* Untrusted: rendered as plain text only. */}
              {hold.findings.map((finding, index) => (
                <li key={index} className="flex items-start gap-2 break-all">
                  <ShieldAlert className="h-4 w-4 mt-0.5 shrink-0" />
                  <span>{finding.pattern} in {finding.file || 'unknown file'}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p>The scan result cannot be read, so what it found is not known.</p>
          )}
        </div>
      )}

      {readFailed && (
        <div className="flex items-center gap-2 text-sm text-red-600 dark:text-red-400 pl-8">
          <span>Could not read the content scan result. Approve stays off.</span>
          <Button variant="outline" size="sm" onClick={() => void reload()}>
            Retry
          </Button>
        </div>
      )}

      {scanHold === 'unknown' && !readFailed && (
        <p className="text-sm text-yellow-700 dark:text-yellow-300 pl-8">
          Checking the content scan. Approve stays off until its result is read.
        </p>
      )}
      {scanHold !== 'unknown' && (!inReview || (!hold && reason === 'injection_scan')) && (
        <p className="text-sm text-yellow-700 dark:text-yellow-300 pl-8">
          This task cannot be approved in its current state. Recover it first (the recover API or the task_recover MCP tool), then approve here.
        </p>
      )}

      {error && (
        <div className="text-sm text-red-600 dark:text-red-400 bg-red-50 dark:bg-red-900/20 px-3 py-2 rounded pl-8">
          {error}
        </div>
      )}

      <div className="flex gap-2 pl-8">
        <Button
          onClick={handleViewPlanHtml}
          className="bg-yellow-500 hover:bg-yellow-600 text-black font-medium"
        >
          <ExternalLink className="mr-2 h-4 w-4" />
          View Plan
        </Button>
        <Button
          onClick={handleApprovePlan}
          disabled={isApproving || !canApprove}
          className="bg-green-500 hover:bg-green-600 text-white"
        >
          {isApproving ? (
            <>
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              Approving...
            </>
          ) : (
            <>
              <CheckCircle2 className="mr-2 h-4 w-4" />
              {hold ? 'Approve Despite the Warning' : 'Approve Plan & Continue'}
            </>
          )}
        </Button>
      </div>
    </div>
  );
}
