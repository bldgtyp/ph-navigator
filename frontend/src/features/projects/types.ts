export type CertificationProgram = "phi" | "phius";

export type ProjectVersion = {
  id: string;
  project_id: string;
  name: string;
  kind: "working" | "submitted" | "closed" | "snapshot";
  locked: boolean;
  schema_version: number;
  body_size_bytes: number;
  created_at: string;
  updated_at: string;
};

export type ProjectSummary = {
  id: string;
  owner_id: string;
  owner_display_name: string | null;
  name: string;
  /** User-settable public-facing alias; null when unset. */
  public_alias: string | null;
  /**
   * Public-facing title, server-derived as `public_alias ?? name`. Render this
   * at every title site (breadcrumb, cards, `<title>`) — never `name` directly.
   */
  display_name: string;
  bt_number: string;
  client: string | null;
  cert_programs: CertificationProgram[];
  phius_number: string | null;
  phius_dropbox_url: string | null;
  active_version_id: string | null;
  last_saved_at: string | null;
  created_at: string;
  updated_at: string;
};

export type ProjectDetail = ProjectSummary & {
  versions: ProjectVersion[];
  active_version: ProjectVersion | null;
  access_mode: "editor" | "viewer";
};

export type ProjectListResponse = {
  projects: ProjectSummary[];
  grouped: boolean;
};

export type ProjectDeleteCounts = {
  versions: number;
  drafts: number;
  status_items: number;
  assets: number;
  jobs: number;
  mcp_tokens: number;
  table_views: number;
};

export type ProjectDeletedSummary = ProjectSummary & {
  deleted_at: string;
  deleted_by: string | null;
  hard_delete_after: string | null;
  can_restore: boolean;
  counts: ProjectDeleteCounts;
};

export type ProjectDeletedListResponse = {
  projects: ProjectDeletedSummary[];
};

export type ProjectBulkDeleteItem = {
  project_id: string;
  ok: boolean;
  deleted_at: string | null;
  hard_delete_after: string | null;
  already_deleted: boolean;
  counts: ProjectDeleteCounts | null;
  error_code: string | null;
  message: string | null;
};

export type ProjectBulkDeleteResponse = {
  mode: "soft";
  items: ProjectBulkDeleteItem[];
};

export type CreateProjectPayload = {
  name: string;
  bt_number: string;
  client: string | null;
  cert_programs: CertificationProgram[];
  phius_number: string | null;
  phius_dropbox_url: string | null;
};

// `public_alias` is settable only via update (project settings), not at
// creation — the backend's create contract rejects unknown fields.
export type UpdateProjectPayload = Partial<CreateProjectPayload> & {
  public_alias?: string | null;
};

export type BtNumberAvailability = {
  available: boolean;
  conflict: { id: string; name: string } | null;
};

export type EpwParsedLocation = {
  latitude: number | null;
  longitude: number | null;
  elevation_m: number | null;
  time_zone: string | null;
  time_zone_offset_hours: number | null;
  city: string | null;
  state: string | null;
  country: string | null;
  source: string | null;
  wmo: string | null;
};

export type EpwParseResponse = {
  asset_id: string;
  filename: string;
  suggestion: EpwParsedLocation;
};

export type EpwDescriptor = {
  id: string;
  filename: string | null;
  source_url: string | null;
  parsed_location: EpwParsedLocation | null;
};

export type EditableProjectLocationFields = {
  latitude: number | null;
  longitude: number | null;
  elevation_m: number | null;
  time_zone: string | null;
  true_north_deg: number | null;
  street_address: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  epw_asset_id: string | null;
  epw_source_url: string | null;
};

export type ProjectLocationFields = EditableProjectLocationFields & {
  full_site_address: string | null;
  county: string | null;
  county_fips: string | null;
  country: string | null;
  climate_zone: string | null;
  geodata_provenance: Record<string, string>;
};

export type ProjectLocation = ProjectLocationFields & {
  is_set: boolean;
  updated_at: string | null;
  epw: EpwDescriptor | null;
};

export type UpdateProjectLocationPayload = Partial<EditableProjectLocationFields>;

export type ProjectLocationUpdateResponse = {
  location: ProjectLocation;
  warnings: string[];
};

export type ElevationLookupPayload = {
  latitude: number;
  longitude: number;
};

// Stateless elevation suggestion for the Set Location modal. `elevation_m` is
// null when neither provider answered; `warning` then says why.
export type ElevationLookupResult = {
  elevation_m: number | null;
  source: string | null;
  warning: string | null;
};

export type GeocodeProjectLocationCandidate = {
  result_type: "address" | "locality";
  label: string;
  latitude: number;
  longitude: number;
  street_address: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  full_site_address: string | null;
  country: string | null;
  source: string;
};

export type GeocodeProjectLocationResponse = {
  candidates: GeocodeProjectLocationCandidate[];
};
