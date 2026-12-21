import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { loadCriteria } from "./criteria.mjs";
import { SCENARIOS } from "./scenarios.mjs";

const axe = createRequire(import.meta.url)("axe-core");
const criteria = loadCriteria();
const checks = Object.values(criteria).flatMap((c) => c.checks);

test("criteria.yaml lists the 106 RGAA 4.1.2 criteria with the checklist levels", () => {
  assert.equal(Object.keys(criteria).length, 106);
  const levels = Object.values(criteria).reduce((n, c) => ({ ...n, [c.level]: (n[c.level] ?? 0) + 1 }), {});
  assert.deepEqual(levels, { auto: 10, semi: 34, manual: 62 });
});

test("every axe rule exists in the pinned axe-core", () => {
  const rules = new Set(axe.getRules().map((r) => r.ruleId));
  const unknown = checks.filter((c) => c.startsWith("axe:") && !rules.has(c.slice(4)));
  assert.deepEqual(unknown, []);
});

test("every scenario is implemented, and every implemented scenario is used", () => {
  const used = new Set(checks.filter((c) => c.startsWith("scenario:")).map((c) => c.slice(9)));
  assert.deepEqual([...used].filter((s) => !(s in SCENARIOS)), []);
  assert.deepEqual(Object.keys(SCENARIOS).filter((s) => !used.has(s)), []);
});

test("coverage is consistent with the checks", () => {
  for (const [id, c] of Object.entries(criteria)) {
    assert.ok(["full", "partial", "none"].includes(c.coverage), id);
    assert.equal(c.checks.length === 0, c.coverage === "none", `${id}: checks and coverage disagree`);
    assert.ok(checks.every((check) => /^(axe|scenario):[a-z0-9-]+$/.test(check)), id);
  }
});

// MAIR-1374: every criterion is decided, by the checks (full) or by the AI with an explanation.
test("every criterion the checks do not decide says why and how the AI judges it", async () => {
  const { AI_CRITERIA } = await import("./extract.mjs");
  for (const [id, c] of Object.entries(criteria)) {
    if (c.coverage === "full") {
      assert.equal(c.why ?? c.ai ?? c.ask, undefined, `${id}: a full criterion has no why / ai / ask`);
      continue;
    }
    assert.ok(typeof c.why === "string" && c.why.length > 20, `${id}: why`);
    if (c.ai === "review") assert.ok(typeof c.ask === "string" && c.ask.endsWith("?") || /\.$/.test(c.ask ?? ""), `${id}: ask`);
    else assert.equal(AI_CRITERIA[id], c.ai, `${id}: ai kind matches extract.mjs`);
  }
  for (const id of Object.keys(AI_CRITERIA)) assert.notEqual(criteria[id].ai, "review", `${id} is extracted as an element`);
});

test("MAIR-1374: the mechanical criteria are decided by the checks", () => {
  for (const id of ["5.4", "5.7", "10.11", "13.8"]) assert.equal(criteria[id].coverage, "full", id);
  assert.ok(criteria["5.7"].checks.includes("scenario:header-association"));
  assert.ok(criteria["13.8"].checks.includes("scenario:moving-content"));
});
