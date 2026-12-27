export type McpScope =
  | "project:read"
  | "project:write"
  | "asset:read"
  | "asset:write"
  | "catalog:read"
  | "project:create"
  | "catalog:write";

export type McpTokenRecord = {
  id: string;
  project_id: string | null;
  label: string;
  token_prefix: string;
  scopes: McpScope[];
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
};

export type McpTokenListResponse = {
  tokens: McpTokenRecord[];
};

export type McpTokenIssuePayload = {
  label: string;
  scopes: McpScope[];
  expires_at: string | null;
};

export type McpTokenIssueResponse = {
  token: string;
  token_record: McpTokenRecord;
};

export type DeviceAuthorizationStatus = "pending" | "approved" | "denied" | "expired" | "redeemed";

export type DeviceAuthorization = {
  user_code: string;
  label: string;
  scopes: McpScope[];
  status: DeviceAuthorizationStatus;
  expires_at: string;
};

export type DeviceAuthorizationDecision = "approve" | "deny";
