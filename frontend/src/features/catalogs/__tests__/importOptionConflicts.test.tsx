import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { ApiRequestError } from "../../../shared/api/client";
import * as frameApi from "../frame-types/import_export/api";
import { ImportDialog as FrameImportDialog } from "../frame-types/import_export/ImportDialog";
import * as glazingApi from "../glazing-types/import_export/api";
import { ImportDialog as GlazingImportDialog } from "../glazing-types/import_export/ImportDialog";

function refusal(
  status: number,
  errorCode: string,
  details: Record<string, unknown> = {},
): ApiRequestError {
  return new ApiRequestError({ status, statusText: "" } as Response, {
    error_code: errorCode,
    message: "refused",
    request_id: "req",
    details,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe.each([
  { name: "frame", api: frameApi, Dialog: FrameImportDialog },
  { name: "glazing", api: glazingApi, Dialog: GlazingImportDialog },
])("$name import refused because of an option change", ({ api, Dialog }) => {
  async function openReport() {
    const user = userEvent.setup();
    const onBlockedByRename = vi.fn();
    vi.spyOn(api, "previewCatalogImportRaw").mockResolvedValue({
      token: "tok-1",
      schema_version: 2,
      counts: { new: 1, matched: 0, errored: 0, warnings: 0, dropped: 0 },
      warnings: [],
      errors: [],
      rows_preview: [],
    });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Dialog onClose={() => {}} onBlockedByRename={onBlockedByRename} />
      </QueryClientProvider>,
    );
    const file = new File(["{}"], "catalog.json", { type: "application/json" });
    await user.upload(screen.getByTestId("import-dialog-file"), file);
    const importButton = await screen.findByRole("button", { name: /^Import 1 row/ });
    return { user, importButton, onBlockedByRename };
  }

  test("an unfinished rename is shown, and the preview is kept to import again", async () => {
    const { user, importButton, onBlockedByRename } = await openReport();
    const commit = vi
      .spyOn(api, "commitCatalogImport")
      .mockRejectedValueOnce(
        refusal(409, "catalog_option_cascade_running", { job_id: "catjob_1", status: "failed" }),
      )
      .mockResolvedValueOnce({ inserted: 1, inserted_ids: ["rec1"], skipped_conflict_ids: [] });

    await user.click(importButton);
    expect(await screen.findByTestId("import-dialog-error")).toHaveTextContent(/has not finished/);
    expect(onBlockedByRename).toHaveBeenCalledExactlyOnceWith("catjob_1");

    await user.click(screen.getByRole("button", { name: /^Import 1 row/ }));
    expect(await screen.findByText(/Imported 1 row/)).toBeVisible();
    expect(commit.mock.calls.map(([token]) => token)).toEqual(["tok-1", "tok-1"]);
  });

  test("a changed option sends the user back to choosing the file", async () => {
    const { user, importButton } = await openReport();
    vi.spyOn(api, "commitCatalogImport").mockRejectedValueOnce(
      refusal(410, "catalog_import_preview_stale"),
    );

    await user.click(importButton);

    expect(await screen.findByTestId("import-dialog-error")).toHaveTextContent(
      /changed after the preview/,
    );
    expect(screen.getByTestId("import-dialog-file")).toBeVisible();
  });
});
