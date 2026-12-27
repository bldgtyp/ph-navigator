import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { findNodeVersionViolations } from "./lib/node-version.mjs";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const WORKFLOWS = path.join(REPO_ROOT, ".github", "workflows");

const read = (...parts) => fs.readFileSync(path.join(...parts), "utf8");

const violations = findNodeVersionViolations({
  packageJson: read(REPO_ROOT, "frontend", "package.json"),
  workflows: Object.fromEntries(
    fs
      .readdirSync(WORKFLOWS)
      .filter((name) => /\.ya?ml$/.test(name))
      .map((name) => [name, read(WORKFLOWS, name)]),
  ),
  blueprint: read(REPO_ROOT, "render.prod.yaml"),
});

if (violations.length > 0) {
  console.error("Node versions disagree with engines.node in frontend/package.json:");
  for (const violation of violations) {
    console.error(`  ${violation}`);
  }
  process.exit(1);
}
