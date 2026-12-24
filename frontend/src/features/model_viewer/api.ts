import { fetchJson, getApiBaseUrl } from "../../shared/api/client";
import type {
  CombinedModelData,
  HbjsonFile,
  HbjsonFileCreatePayload,
  HbjsonFileListResponse,
  HbjsonFileUpdatePayload,
  SunPathAndCompassModelData,
} from "./types";

export async function fetchHbjsonFiles(
  projectId: string,
  signal?: AbortSignal,
): Promise<HbjsonFileListResponse> {
  return fetchJson<HbjsonFileListResponse>(`/api/v1/projects/${projectId}/hbjson-files`, {
    signal,
  });
}

/** The post-upload link step: attach a completed hbjson asset to the file list. */
export async function createHbjsonFile(
  projectId: string,
  payload: HbjsonFileCreatePayload,
): Promise<HbjsonFile> {
  return fetchJson<HbjsonFile>(`/api/v1/projects/${projectId}/hbjson-files`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateHbjsonFile(
  projectId: string,
  fileId: string,
  payload: HbjsonFileUpdatePayload,
): Promise<HbjsonFile> {
  return fetchJson<HbjsonFile>(`/api/v1/projects/${projectId}/hbjson-files/${fileId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteHbjsonFile(projectId: string, fileId: string): Promise<void> {
  await fetchJson<void>(`/api/v1/projects/${projectId}/hbjson-files/${fileId}`, {
    method: "DELETE",
  });
}

export function hbjsonFileDownloadPath(projectId: string, fileId: string): string {
  return `${getApiBaseUrl()}/api/v1/projects/${projectId}/hbjson-files/${fileId}/download`;
}

export async function fetchModelData(
  projectId: string,
  fileId: string,
  signal?: AbortSignal,
): Promise<CombinedModelData> {
  return fetchJson<CombinedModelData>(
    `/api/v1/projects/${projectId}/hbjson-files/${fileId}/model_data`,
    // The server can rebuild a file's model data. Browsers hold copies sent as
    // `immutable` for a year (before issue 146), so ask them to recheck.
    { signal, cache: "no-cache" },
  );
}

/** The project's annual sun path, or `null` when no location is set. */
export async function fetchSunPath(
  projectId: string,
  signal?: AbortSignal,
): Promise<SunPathAndCompassModelData | null> {
  return fetchJson<SunPathAndCompassModelData | null>(`/api/v1/projects/${projectId}/sun-path`, {
    signal,
  });
}
