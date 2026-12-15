import assert from "node:assert/strict";
import test from "node:test";
import { classify, normalize, versionsOnly } from "./mechanical.mjs";

const diffOf = (path, removed, added) =>
  `diff --git a/${path} b/${path}\nindex 1..2 100644\n--- a/${path}\n+++ b/${path}\n@@ -1 +1 @@\n${removed.map((l) => `-${l}`).join("\n")}\n${added.map((l) => `+${l}`).join("\n")}\n`;

test("MAIR-1248 versions, shas and digests are normalized", () => {
  assert.equal(normalize('"@mairie360/lib-components": "2.15.1",'), normalize('"@mairie360/lib-components": "2.16.0",'));
  assert.equal(normalize("uses: mairie360/CICD/.github/workflows/APIs_cicd.yml@v5.18.0"), normalize("uses: mairie360/CICD/.github/workflows/APIs_cicd.yml@v5.19.0"));
  assert.equal(normalize('"@mairie360/bff-mairie360-openapi": "0.0.0-dev-1a2b3c4"'), normalize('"@mairie360/bff-mairie360-openapi": "0.0.0-dev-9f8e7d6"'));
  assert.equal(normalize("FROM node:24@sha256:" + "a".repeat(64)), normalize("FROM node:24@sha256:" + "b".repeat(64)));
  assert.notEqual(normalize('"port": 3000'), normalize('"port": 3001'));
});

test("MAIR-1248 a version-only change is mechanical, a new or changed line is not", () => {
  assert.equal(versionsOnly({ removed: ['- "a": "1.0.0"'], added: ['+ "a": "1.1.0"'] }), true);
  assert.equal(versionsOnly({ removed: [], added: ['+ "b": "1.0.0"'] }), false, "a new dependency");
  assert.equal(versionsOnly({ removed: ['- "a": "1.0.0"'], added: ['+ "b": "1.0.0"'] }), false, "another package");
});

test("MAIR-1248 a Renovate-style bump with its lockfile is mechanical", () => {
  const diff = diffOf("package.json", ['    "@mairie360/lib-components": "2.15.1",'], ['    "@mairie360/lib-components": "2.16.0",'])
    + diffOf("package-lock.json", ['      "version": "2.15.1",'], ['      "version": "2.16.0",', '      "integrity": "x",']);
  const result = classify({ changedFiles: ["package.json", "package-lock.json"], diff });
  assert.deepEqual(result, { mechanical: true, kinds: ["lockfile", "version bump"], reasons: [] });
});

test("MAIR-1248 a contract regeneration is mechanical when the contract package is bumped", () => {
  const bump = diffOf("package.json", ['    "@mairie360/bff-mairie360-openapi": "0.0.0-dev-1a2b3c4",'], ['    "@mairie360/bff-mairie360-openapi": "0.0.0-dev-9f8e7d6",']);
  const contract = diffOf("contracts/openapi.json", ['  "paths": {}'], ['  "paths": { "/new": {} }']);
  assert.equal(classify({ changedFiles: ["package.json", "package-lock.json", "contracts/openapi.json"], diff: bump + contract }).mechanical, true);
  // Without the bump (a BFF editing its source contract) it is functional.
  const alone = classify({ changedFiles: ["contracts/openapi.json"], diff: contract });
  assert.equal(alone.mechanical, false);
  assert.match(alone.reasons[0], /contracts\/openapi\.json/);
});

test("MAIR-1248 CICD pin bumps in workflows and Cargo.toml version bumps are mechanical", () => {
  const diff = diffOf(".github/workflows/cicd.yml",
    ["    uses: mairie360/CICD/.github/workflows/APIs_cicd.yml@v5.18.0", "      cicd_version: v5.18.0"],
    ["    uses: mairie360/CICD/.github/workflows/APIs_cicd.yml@v5.19.0", "      cicd_version: v5.19.0"])
    + diffOf("Cargo.toml", ['mairie360_api_lib = { version = "7.0.0", features = ["otel"] }'], ['mairie360_api_lib = { version = "7.1.0", features = ["otel"] }'])
    + diffOf("Cargo.lock", ['version = "7.0.0"'], ['version = "7.1.0"']);
  assert.equal(classify({ changedFiles: [".github/workflows/cicd.yml", "Cargo.toml", "Cargo.lock"], diff }).mechanical, true);
});

test("MAIR-1248 any source, test or doc change makes the PR functional", () => {
  const diff = diffOf("package.json", ['"a": "1.0.0"'], ['"a": "1.1.0"']) + diffOf("src/app.ts", ["x"], ["y"]);
  const result = classify({ changedFiles: ["package.json", "src/app.ts"], diff });
  assert.equal(result.mechanical, false);
  assert.deepEqual(result.reasons, ["src/app.ts is not a lockfile, a regenerated contract or a version-only change"]);
  const workflow = diffOf(".github/workflows/cicd.yml", ["    permissions: read"], ["    permissions: write"]);
  assert.equal(classify({ changedFiles: [".github/workflows/cicd.yml"], diff: workflow }).mechanical, false);
  assert.equal(classify({ changedFiles: [], diff: "" }).mechanical, false);
});

test("MAIR-1248 the CLI lets a mechanical PR through without the section, never a functional one", async () => {
  const { mkdtempSync, readFileSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { main } = await import("./check.mjs");
  const dir = mkdtempSync(join(tmpdir(), "gdpr-mechanical-"));
  const bump = diffOf("package.json", ['    "@mairie360/lib-components": "2.15.1",'], ['    "@mairie360/lib-components": "2.16.0",']);
  const run = async (changed, diff) => {
    for (const [name, text] of [["body.md", "## What\nBump.\n"], ["changed.txt", changed], ["diff.patch", diff], ["inventory.yaml", "version: 1\n"]]) writeFileSync(join(dir, name), text);
    const args = ["body.md", "changed.txt", "diff.patch", "inventory.yaml"].map((f) => join(dir, f));
    return main([...args, join(dir, "report")], { env: { GDPR_AI: "off" }, log: () => {}, annotate: () => {} });
  };
  assert.equal(await run("package.json\npackage-lock.json\n", bump), 0);
  assert.match(readFileSync(join(dir, "report", "summary.md"), "utf8"), /Mechanical PR \(MAIR-1248\)/);
  assert.deepEqual(JSON.parse(readFileSync(join(dir, "report", "report.json"), "utf8")).mechanical, ["lockfile", "version bump"]);
  assert.equal(await run("package.json\nsrc/page.tsx\n", bump + diffOf("src/page.tsx", ["a"], ["b"])), 1);
  assert.match(readFileSync(join(dir, "report", "summary.md"), "utf8"), /no "Personal data" section/);
});

test("MAIR-1248 the Deploiment PR of promote-all (image tags only) is mechanical", () => {
  const diff = diffOf("clusters/mairie360/instances/staging/values.yaml",
    ['      image: { repository: ghcr.io/mairie360/auth-api, tag: "staging-027ad7a" }', '    tag: "staging-3ae94f8"'],
    ['      image: { repository: ghcr.io/mairie360/auth-api, tag: "staging-1b2c3d4" }', '    tag: "staging-5e6f7a8"']);
  assert.equal(classify({ changedFiles: ["clusters/mairie360/instances/staging/values.yaml"], diff }).mechanical, true);
  const env = diffOf("clusters/_base/prod.yaml", ['        - { name: RATE_LIMIT, value: "on" }'], ['        - { name: RATE_LIMIT, value: "off" }']);
  assert.equal(classify({ changedFiles: ["clusters/_base/prod.yaml"], diff: env }).mechanical, false);
});
