// `engines.node` in frontend/package.json is the one place that sets the Node
// version, and pnpm enforces it. This covers the files pnpm cannot see: a
// production NODE_VERSION outside the range fails the next Render build.

/** Returns one message per file that disagrees with `engines.node`. */
export function findNodeVersionViolations({ packageJson, workflows, blueprint }) {
  const wanted = JSON.parse(packageJson).engines?.node ?? "";
  const major = /^(\d+)\.x$/.exec(wanted)?.[1];
  if (!major) {
    return [`frontend/package.json: engines.node is "${wanted}"; write it as "<major>.x"`];
  }

  const violations = [];
  for (const [name, text] of Object.entries(workflows)) {
    text.split("\n").forEach((line, index) => {
      if (/^\s*(?:- )?node-version:/.test(line)) {
        violations.push(
          `.github/workflows/${name}:${index + 1}: use "node-version-file: frontend/package.json"`,
        );
      }
    });
  }

  const entries = blueprint.matchAll(/key: NODE_VERSION\s+value: ["']?(\d+)\./g);
  const production = Array.from(entries, (match) => match[1]);
  if (production.length === 0 || production.some((version) => version !== major)) {
    violations.push(
      `render.prod.yaml: NODE_VERSION is ${production.join(", ") || "missing"}; it must be a Node ${major} ` +
        "release, in the file and in the ph-navigator-web dashboard",
    );
  }
  return violations;
}
