import type { McpScope } from "./types";

export const CATALOG_READ_SCOPE_LABEL = "Read the shared material, frame, and glazing libraries";

export const PROJECT_CREATE_SCOPE_LABEL = "Create new projects owned by your account";

export const CATALOG_WRITE_SCOPE_LABEL =
  "Add rows to the shared material, frame, and glazing libraries";

/** Plain-language chips on the approval page; other scopes show their raw name. */
export const MCP_SCOPE_LABELS: Partial<Record<McpScope, string>> = {
  "catalog:read": CATALOG_READ_SCOPE_LABEL,
  "project:create": PROJECT_CREATE_SCOPE_LABEL,
  "catalog:write": CATALOG_WRITE_SCOPE_LABEL,
};

export const REQUIRED_MCP_SCOPE: McpScope = "project:read";

export const MCP_SCOPES: McpScope[] = [
  REQUIRED_MCP_SCOPE,
  "project:write",
  "asset:read",
  "asset:write",
];
