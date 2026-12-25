import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

// The architecture rules below replace sentences in the agent docs. Each message says how to fix
// the finding, because the message is now where a contributor meets the rule. Planted-violation
// tests: scripts/lib/eslint-architecture.test.mjs.

const TESTS = ["**/__tests__/**", "**/*.test.{ts,tsx}", "**/testing/**", "tests/**"];

const SECOND_STACK = {
  group: [
    "axios",
    "swr",
    "redux",
    "react-redux",
    "@reduxjs/*",
    "jotai",
    "recoil",
    "mobx*",
    "styled-components",
    "@emotion/*",
    "tailwind*",
    "@mui/*",
    "antd",
    "ag-grid*",
  ],
  message:
    "The stack already covers this: fetchJson + TanStack Query (server state), Zustand (shared client state), plain CSS tokens + shared/ui (look), shared/ui/data-table (grids).",
};

const RADIX = {
  group: ["@radix-ui/*"],
  message:
    "Use the shared/ui wrapper (ModalDialog, AppMenu, Tooltip, AutocompleteSelect); wrap a new Radix primitive there first.",
};

const FEATURES_FROM_SHARED = {
  group: ["**/features/**", "@/features/**"],
  message:
    "shared/ is domain-neutral: take this as a prop or slot, or move the component into its feature.",
};

const restrictedImports = (...patterns) => ["error", { patterns }];

// A feature api.ts function called inside an effect is not visible to a syntax rule, so
// frontend/.instructions.md keeps that half of the rule as prose.
const NO_FETCH_IN_EFFECT = {
  selector:
    ":matches(CallExpression[callee.name='useEffect'], CallExpression[callee.property.name='useEffect']) CallExpression[callee.name=/^(fetchJson|fetch|fetchBlob)$/]",
  message: "Load server data with a TanStack Query hook in the feature's hooks.ts, not useEffect.",
};

const FETCH_MESSAGE =
  "Use fetchJson from shared/api/client: it adds the request id, CSRF header, credentials and error envelope.";

const NO_QUALIFIED_FETCH = {
  selector: "MemberExpression[object.name=/^(window|globalThis|self)$/][property.name='fetch']",
  message: FETCH_MESSAGE,
};

const NO_FETCH_IN_COMPONENT = {
  selector: "CallExpression[callee.name='fetchJson']",
  message:
    "Call the endpoint from the feature's api.ts and consume it through a query or mutation hook.",
};

const HAND_ROLLED_MODAL = {
  selector:
    "JSXAttribute[name.name='aria-modal']:not([value.value='false']), JSXOpeningElement[name.name='dialog']",
  message:
    "Use ModalDialog + DialogActions from shared/ui: Cancel on the left, one verb-labelled primary on the right.",
};

const IDENTIFIER_LABEL = {
  selector: [
    "ObjectExpression:has(> Property[key.name='isIdentifier'][value.value=true]) > Property[key.name='header'][value.value=/^(Name|Record-ID)$/]",
    "CallExpression[callee.name=/^identifierColumn/] > ObjectExpression > Property[key.name=/^(header|fallbackHeader)$/][value.value=/^(Name|Record-ID)$/]",
  ].join(", "),
  message:
    'Label the identifier column "Display Name": "Name" is ambiguous and "Record-ID" collides with the hidden row key.',
};

export default tseslint.config(
  { ignores: ["dist", "build", "node_modules"] },
  // An eslint-disable that no longer suppresses anything fails, so recorded debt can only shrink.
  { linterOptions: { reportUnusedDisableDirectives: "error" } },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: TESTS,
    rules: {
      "no-alert": "error",
      "no-restricted-imports": restrictedImports(SECOND_STACK, RADIX),
      "no-restricted-globals": [
        "error",
        {
          name: "fetch",
          message: FETCH_MESSAGE,
        },
      ],
      "no-restricted-syntax": ["error", NO_FETCH_IN_EFFECT, NO_QUALIFIED_FETCH, IDENTIFIER_LABEL],
    },
  },
  {
    files: ["src/**/*.tsx"],
    ignores: TESTS,
    rules: {
      "no-restricted-syntax": [
        "error",
        NO_FETCH_IN_EFFECT,
        NO_QUALIFIED_FETCH,
        NO_FETCH_IN_COMPONENT,
        HAND_ROLLED_MODAL,
        IDENTIFIER_LABEL,
      ],
    },
  },
  {
    files: ["src/shared/**/*.{ts,tsx}"],
    ignores: TESTS,
    rules: {
      "no-restricted-imports": restrictedImports(SECOND_STACK, FEATURES_FROM_SHARED),
      "no-restricted-syntax": [
        "error",
        NO_FETCH_IN_EFFECT,
        NO_QUALIFIED_FETCH,
        NO_FETCH_IN_COMPONENT,
        IDENTIFIER_LABEL,
      ],
    },
  },
  {
    // The DataTable's project-document adapter and the status vocabulary still reach into features/.
    // Existing debt: shrink this list, never extend it.
    files: [
      "src/shared/ui/data-table/feature/{types,useJournaledSliceCommit,useSliceTableController}.ts",
      "src/shared/ui/StatusSelect.tsx",
      "src/shared/ui/report-table/{StatusPill,BulkStatusAction}.tsx",
      "src/shared/ui/data-table/status.ts",
      "src/shared/ui/report-table/useReportSelection.ts",
    ],
    rules: { "no-restricted-imports": restrictedImports(SECOND_STACK) },
  },
  {
    // The one HTTP client, and presigned object-store uploads, which must not carry app headers.
    files: ["src/shared/api/client.ts", "src/features/assets/api.ts"],
    rules: { "no-restricted-globals": "off" },
  },
);
