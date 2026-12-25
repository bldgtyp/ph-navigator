// Each architecture rule in eslint.config.js replaced prose in the agent docs. If a selector or
// glob silently stops matching, nothing enforces the rule, so every rule gets a planted violation.
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ESLint } from "eslint";
import { beforeAll, expect, it } from "vitest";

const FRONTEND_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
let eslint;

beforeAll(() => {
  eslint = new ESLint({ cwd: FRONTEND_ROOT });
});

async function errorsFor(filePath, code) {
  const [result] = await eslint.lintText(code, { filePath: path.join(FRONTEND_ROOT, filePath) });
  return result.messages.filter((m) => m.severity === 2).map((m) => `${m.ruleId}: ${m.message}`);
}

const FEATURE_TS = "src/features/spaces/planted.ts";
const FEATURE_TSX = "src/features/spaces/components/Planted.tsx";
const SHARED_TSX = "src/shared/ui/Planted.tsx";

it.each([
  ["raw fetch", FEATURE_TS, 'export const x = () => fetch("/a");', "Use fetchJson"],
  ["window.fetch", FEATURE_TS, 'export const x = () => window.fetch("/a");', "Use fetchJson"],
  [
    "loading in a React.useEffect",
    FEATURE_TS,
    'import * as React from "react";\nimport { fetchJson } from "../../shared/api/client";\nexport function useX() { React.useEffect(() => { void fetchJson("/a"); }, []); }',
    "TanStack Query hook",
  ],
  ["native dialog", FEATURE_TSX, "export const X = () => <dialog open />;", "ModalDialog"],
  [
    "ambiguous label through the column builder",
    FEATURE_TSX,
    'declare function identifierColumnDef(o: object): object;\nexport const c = identifierColumnDef({ header: "Name" });',
    "Display Name",
  ],
  ["native confirm", FEATURE_TS, 'export const x = () => window.confirm("Sure?");', "no-alert"],
  [
    "second HTTP stack",
    FEATURE_TS,
    'import a from "axios";\nexport const x = a;',
    "The stack already",
  ],
  [
    "CSS-in-JS",
    FEATURE_TSX,
    'import s from "styled-components";\nexport const x = s;',
    "plain CSS",
  ],
  [
    "Radix in a feature",
    FEATURE_TSX,
    'import * as D from "@radix-ui/react-dialog";\nexport const x = D;',
    "ModalDialog",
  ],
  [
    "shared importing a feature",
    SHARED_TSX,
    'import { a } from "../../features/spaces/api";\nexport const x = a;',
    "domain-neutral",
  ],
  [
    "loading in an effect",
    FEATURE_TS,
    'import { useEffect } from "react";\nimport { fetchJson } from "../../shared/api/client";\nexport function useX() { useEffect(() => { void fetchJson("/a"); }, []); }',
    "TanStack Query hook",
  ],
  [
    "endpoint call in a component",
    FEATURE_TSX,
    'import { fetchJson } from "../../../shared/api/client";\nexport const x = () => fetchJson("/a");',
    "feature's api.ts",
  ],
  [
    "hand-rolled modal",
    FEATURE_TSX,
    'export const X = () => <div role="dialog" aria-modal="true" />;',
    "ModalDialog + DialogActions",
  ],
  [
    "ambiguous identifier label",
    FEATURE_TSX,
    'export const c = { id: "n", header: "Name", isIdentifier: true };',
    "Display Name",
  ],
])("%s is an error that names the fix", async (_name, filePath, code, fix) => {
  const errors = await errorsFor(filePath, code);
  expect(errors).toHaveLength(1);
  expect(errors[0]).toContain(fix);
});

it("allows the sanctioned forms", async () => {
  expect(
    await errorsFor(
      FEATURE_TS,
      'import { useQuery } from "@tanstack/react-query";\nimport { fetchJson } from "../../shared/api/client";\nexport const useX = () => useQuery({ queryKey: ["x"], queryFn: () => fetchJson("/a") });',
    ),
  ).toEqual([]);
  expect(await errorsFor(FEATURE_TSX, 'export const c = { id: "n", header: "Name" };')).toEqual([]);
  expect(
    await errorsFor(
      FEATURE_TSX,
      'export const X = () => <div role="dialog" aria-modal="false" />;',
    ),
  ).toEqual([]);
});
