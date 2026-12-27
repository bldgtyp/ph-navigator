import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import * as api from "../api";
import { CatalogOptionCascadeProgressModal } from "../components/CatalogOptionCascadeModal";
import type { CatalogOptionJob } from "../types";

const POLL_MS = 750;

function failedJob(error: string, finishedAt: string): CatalogOptionJob {
  return {
    id: "catjob_1",
    catalog_table: "frame_types",
    field_key: "manufacturer",
    status: "failed",
    progress: 100,
    created_by: "user_1",
    operations: [{ kind: "rename", old_label: "Old", new_label: "New" }],
    total_projects: 1,
    processed_projects: 1,
    current_project_id: null,
    project_results: [
      {
        project_id: "project_1",
        project_name: "Sample project",
        status: "failed",
        refs_rewritten: 0,
        filters_rewritten: 0,
        drafts_rewritten: 0,
        version_created: false,
        error: `${error} (project)`,
      },
    ],
    result: {
      projects_touched: 0,
      refs_rewritten: 0,
      filters_rewritten: 0,
      drafts_rewritten: 0,
      versions_created: 0,
      failures: 1,
    },
    error,
    created_at: "2026-01-01T00:00:00Z",
    started_at: "2026-01-01T00:00:01Z",
    heartbeat_at: "2026-01-01T00:00:01Z",
    finished_at: finishedAt,
  };
}

const firstFailure = failedJob("First failure.", "2026-01-01T00:00:02Z");

async function wait(ms: number) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

async function openAndRetry() {
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CatalogOptionCascadeProgressModal jobId="catjob_1" onClose={onClose} />
    </QueryClientProvider>,
  );
  await wait(0);
  fireEvent.click(screen.getByRole("button", { name: "Retry project update" }));
  await wait(0);
  return onClose;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(api, "retryCatalogOptionJob").mockResolvedValue(firstFailure);
});

afterEach(() => {
  focusManager.setFocused(undefined);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("a retry that never starts gives Retry and Close back", async () => {
  vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  const onClose = await openAndRetry();

  // Still starting: the old failure must not flash.
  await wait(POLL_MS * 2);
  expect(screen.queryByText(/First failure/)).toBeNull();
  expect(screen.getByText("Updating project references…")).toBeVisible();

  await wait(10_000);
  expect(screen.getByText("First failure.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Retry project update" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledOnce();
});

test("a retry that finished while the tab was hidden shows its result", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();

  // React Query does not poll in a hidden tab.
  focusManager.setFocused(false);
  getJob.mockResolvedValue({ ...firstFailure, status: "completed", error: null });
  await wait(10_000);

  expect(screen.getByText("Catalog update complete")).toBeVisible();
});

test("the old failure stays hidden until the last check answers, but not for good", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();

  focusManager.setFocused(false);
  getJob.mockReturnValue(new Promise(() => {}));
  await wait(11_000);
  expect(screen.queryByText("First failure.")).toBeNull();

  await wait(5_000);
  expect(screen.getByText("First failure.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Close" })).toBeVisible();
});

test("a late answer to the last check does not end the next retry", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();
  focusManager.setFocused(false);
  let answerLastCheck: (job: CatalogOptionJob) => void = () => {};
  getJob.mockReturnValue(new Promise((resolve) => (answerLastCheck = resolve)));
  await wait(15_000);

  fireEvent.click(screen.getByRole("button", { name: "Retry project update" }));
  await wait(0);
  answerLastCheck(firstFailure);
  await wait(0);
  expect(screen.queryByText("First failure.")).toBeNull();

  focusManager.setFocused(true);
  getJob.mockResolvedValue({ ...firstFailure, status: "completed", error: null });
  await wait(POLL_MS * 2);
  expect(screen.getByText("Catalog update complete")).toBeVisible();
});

test("a result that has arrived is not checked again", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();
  getJob.mockResolvedValue({ ...firstFailure, status: "completed", error: null });
  await wait(POLL_MS * 2);
  expect(screen.getByText("Catalog update complete")).toBeVisible();

  getJob.mockClear();
  await wait(20_000);
  expect(getJob).not.toHaveBeenCalled();
});

test("a refused retry shows only the failure that came after it", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();
  await wait(10_000);

  getJob.mockResolvedValue(failedJob("Second failure.", "2026-01-01T00:01:00Z"));
  vi.mocked(api.retryCatalogOptionJob).mockRejectedValueOnce(new Error("refused"));
  fireEvent.click(screen.getByRole("button", { name: "Retry project update" }));
  await wait(POLL_MS);

  expect(screen.getByText("Second failure.")).toBeVisible();
  expect(screen.queryByText("refused")).toBeNull();
});

test("a retry refused because the last one started late shows the job's progress", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  await openAndRetry();
  await wait(10_000);

  getJob.mockResolvedValue({ ...firstFailure, status: "running", error: null, finished_at: null });
  vi.mocked(api.retryCatalogOptionJob).mockRejectedValueOnce(new Error("refused"));
  fireEvent.click(screen.getByRole("button", { name: "Retry project update" }));
  await wait(POLL_MS);

  expect(screen.getByText("Updating project references…")).toBeVisible();

  // The refusal is out of date once the job has moved on.
  getJob.mockResolvedValue(failedJob("Second failure.", "2026-01-01T00:01:00Z"));
  await wait(POLL_MS * 2);
  expect(screen.getByText("Second failure.")).toBeVisible();
  expect(screen.queryByText("refused")).toBeNull();
});

test("a retry that fails again before the next poll shows the new failure", async () => {
  const getJob = vi.spyOn(api, "getCatalogOptionJob").mockResolvedValue(firstFailure);
  const onClose = await openAndRetry();

  getJob.mockResolvedValue(failedJob("Second failure.", "2026-01-01T00:01:00Z"));
  await wait(POLL_MS * 2);

  expect(screen.getByText("Second failure.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Retry project update" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledOnce();
});
