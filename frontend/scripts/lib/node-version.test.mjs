import { describe, expect, it } from "vitest";
import { findNodeVersionViolations } from "./node-version.mjs";

const agreeing = {
  packageJson: '{"engines":{"node":"24.x"}}',
  workflows: { "ci.yml": "with:\n  node-version-file: frontend/package.json\n" },
  blueprint: '- key: NODE_VERSION\n  value: "24.22.1"\n',
};

describe("findNodeVersionViolations", () => {
  it("accepts files that agree with engines.node", () => {
    expect(findNodeVersionViolations(agreeing)).toEqual([]);
  });

  it("reports a workflow that names its own version", () => {
    const workflows = { "ci.yml": "with:\n  node-version: 24\n" };
    expect(findNodeVersionViolations({ ...agreeing, workflows })).toEqual([
      expect.stringContaining("ci.yml:2"),
    ]);
  });

  it.each([
    ["on another major version", '- key: NODE_VERSION\n  value: "22.9.0"\n', "NODE_VERSION is 22"],
    [
      "wrong on a second service",
      "- key: NODE_VERSION\n  value: '24.24.0'\n- key: NODE_VERSION\n  value: 22.9.0\n",
      "NODE_VERSION is 24, 22",
    ],
    ["missing", "", "NODE_VERSION is missing"],
  ])("reports a production version that is %s", (_label, blueprint, message) => {
    expect(findNodeVersionViolations({ ...agreeing, blueprint })).toEqual([
      expect.stringContaining(message),
    ]);
  });

  it("reports an engines.node that is not one major version", () => {
    const packageJson = '{"engines":{"node":">=24"}}';
    expect(findNodeVersionViolations({ ...agreeing, packageJson })).toEqual([
      expect.stringContaining("engines.node"),
    ]);
  });
});
