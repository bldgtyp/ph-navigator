import { afterEach, expect, it, vi } from "vitest";
import { fetchModelData } from "../api";

afterEach(() => vi.unstubAllGlobals());

it("rechecks model data with the server instead of trusting the browser cache", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
  vi.stubGlobal("fetch", fetchMock);

  await fetchModelData("project-1", "file-1");

  expect(fetchMock).toHaveBeenCalledWith(
    expect.stringContaining("/projects/project-1/hbjson-files/file-1/model_data"),
    expect.objectContaining({ cache: "no-cache" }),
  );
});
