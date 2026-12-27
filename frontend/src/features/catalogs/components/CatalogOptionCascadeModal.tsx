import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { errorMessage } from "../../../shared/lib/errors";
import { DialogActions } from "../../../shared/ui/DialogActions";
import { ModalDialog } from "../../../shared/ui/ModalDialog";
import { getCatalogOptionJob, retryCatalogOptionJob } from "../api";
import { catalogQueryKeys } from "../query-keys";
import type { CatalogOptionJob } from "../types";

const POLL_MS = 750;
// An accepted retry starts within a poll or two. Past this, it was lost with
// the API process, so give the user Retry and Close back.
const RETRY_START_MS = 10_000;
const LAST_CHECK_MS = 5_000;

export function CatalogOptionCascadeProgressModal({
  jobId,
  onClose,
}: {
  jobId: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  // The failure that Retry was pressed on. Until the retry starts, polls keep
  // returning it; a new failure has another `finished_at`.
  const [retriedFailure, setRetriedFailure] = useState<CatalogOptionJob | null>(null);
  const isRetryStarting = (job: CatalogOptionJob | undefined) =>
    retriedFailure !== null &&
    job?.status === "failed" &&
    job.finished_at === retriedFailure.finished_at;
  const jobQuery = useQuery({
    queryKey: catalogQueryKeys.optionJob(jobId),
    queryFn: ({ signal }) => getCatalogOptionJob(jobId, signal),
    refetchInterval: (query) => {
      const job = query.state.data;
      return isRetryStarting(job) || job?.status === "pending" || job?.status === "running"
        ? POLL_MS
        : false;
    },
  });
  const refetchJob = jobQuery.refetch;
  const retry = useMutation({
    mutationFn: () => retryCatalogOptionJob(jobId),
    onSuccess: (job) => {
      queryClient.setQueryData(catalogQueryKeys.optionJob(jobId), job);
      setRetriedFailure(job);
    },
    // Refused when the last retry started late: show what the job is doing now,
    // and drop the refusal so a later failure does not repeat it.
    onError: async () => {
      const refused = jobQuery.data;
      const { data: job } = await refetchJob();
      if (job?.finished_at !== refused?.finished_at) retry.reset();
    },
  });

  const retryStarting = isRetryStarting(jobQuery.data);
  useEffect(() => {
    if (!retryStarting) return;
    // Off once this retry is over, so a late answer cannot end the next one.
    let current = true;
    const showFailure = () => {
      if (current) setRetriedFailure(null);
    };
    // A hidden tab does not poll, so the retry may have started unseen: check
    // once more, but do not wait for an answer for good.
    const lastCheck = window.setTimeout(
      () => void refetchJob().finally(showFailure),
      RETRY_START_MS,
    );
    const giveUp = window.setTimeout(showFailure, RETRY_START_MS + LAST_CHECK_MS);
    return () => {
      current = false;
      window.clearTimeout(lastCheck);
      window.clearTimeout(giveUp);
    };
  }, [retryStarting, refetchJob]);

  if (jobQuery.isError) {
    return (
      <ModalDialog
        title="Catalog update status unavailable"
        titleId="catalog-option-cascade-status-error-title"
        onClose={onClose}
      >
        <div className="catalog-option-cascade-modal">
          <p className="form-error" role="alert">
            {errorMessage(jobQuery.error, "Could not load the catalog update status.")}
          </p>
          <DialogActions
            busy={false}
            error={null}
            submitLabel="Try again"
            onClose={onClose}
            onConfirm={() => void jobQuery.refetch()}
          />
        </div>
      </ModalDialog>
    );
  }

  const job = jobQuery.data;
  const working =
    job === undefined || job.status === "pending" || job.status === "running" || retryStarting;
  const title = working
    ? "Updating project references…"
    : job.status === "completed"
      ? "Catalog update complete"
      : "Catalog update needs attention";

  return (
    <ModalDialog
      id="catalog-option-cascade-progress"
      title={title}
      titleId="catalog-option-cascade-progress-title"
      onClose={working ? () => undefined : onClose}
      showHeaderClose={!working}
    >
      <div className="catalog-option-cascade-modal" aria-busy={working || undefined}>
        {job === undefined || retryStarting ? (
          <p role="status">Preparing the catalog update…</p>
        ) : (
          <CascadeStatus job={job} working={working} />
        )}
        {job?.status === "failed" && !retryStarting ? (
          <>
            <p className="form-error" role="alert">
              {job.error ?? "The catalog update did not finish."}
            </p>
            {retry.error ? (
              <p className="form-error" role="alert">
                {errorMessage(retry.error, "Could not restart the catalog update.")}
              </p>
            ) : null}
            <DialogActions
              busy={retry.isPending}
              error={null}
              submitLabel={retry.isPending ? "Retrying…" : "Retry project update"}
              onClose={onClose}
              onConfirm={() => retry.mutate()}
            />
          </>
        ) : null}
        {job?.status === "completed" ? (
          <div className="modal-actions">
            <button type="button" className="secondary-button" onClick={onClose}>
              Close
            </button>
          </div>
        ) : null}
      </div>
    </ModalDialog>
  );
}

function CascadeStatus({ job, working }: { job: CatalogOptionJob; working: boolean }) {
  const result = job.result;
  return (
    <>
      <p role="status">
        {working
          ? `${job.processed_projects} of ${job.total_projects} projects updated (${job.progress}%).`
          : `${result.projects_touched} projects updated.`}
      </p>
      <div
        className="catalog-option-cascade-progress"
        role="progressbar"
        aria-label="Project update progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={job.progress}
      >
        <span style={{ width: `${job.progress}%` }} />
      </div>
      <dl className="catalog-option-cascade-summary">
        <div>
          <dt>Projects touched</dt>
          <dd>{result.projects_touched}</dd>
        </div>
        <div>
          <dt>References rewritten</dt>
          <dd>{result.refs_rewritten}</dd>
        </div>
        <div>
          <dt>Filters rewritten</dt>
          <dd>{result.filters_rewritten}</dd>
        </div>
        <div>
          <dt>Failures</dt>
          <dd>{result.failures}</dd>
        </div>
      </dl>
      {job.project_results.length > 0 ? (
        <details className="catalog-option-cascade-projects" open={working}>
          <summary>Project progress</summary>
          <ul>
            {job.project_results.map((project) => (
              <li key={project.project_id} data-status={project.status}>
                <div>
                  <span>{project.project_name}</span>
                  {project.error ? (
                    <p className="catalog-option-cascade-project-error">{project.error}</p>
                  ) : null}
                </div>
                <span>{project.status}</span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </>
  );
}
