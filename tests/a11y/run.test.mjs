import { test } from "node:test";
import assert from "node:assert/strict";
import { DEFAULT_CONCURRENCY, decide, mapLimit, parallelism, summarize } from "./run.mjs";
import { computeCompleteRate, computeRate } from "./rate.mjs";

test("mapLimit keeps the order and never exceeds the limit", async () => {
  let running = 0;
  let peak = 0;
  const out = await mapLimit([30, 5, 20, 1, 10], 2, async (ms, i) => {
    running += 1;
    peak = Math.max(peak, running);
    await new Promise((r) => setTimeout(r, ms));
    running -= 1;
    return i;
  });
  assert.deepEqual(out, [0, 1, 2, 3, 4]);
  assert.equal(peak, 2);
});

test("the concurrency defaults to 4 and is bounded", () => {
  assert.equal(DEFAULT_CONCURRENCY, 4);
  assert.equal(parallelism({}), 4);
  assert.equal(parallelism({ RGAA_CONCURRENCY: "2" }), 2);
  assert.throws(() => parallelism({ RGAA_CONCURRENCY: "0" }), /between 1 and 16/);
  assert.throws(() => parallelism({ RGAA_CONCURRENCY: "x" }), /between 1 and 16/);
});

// MAIR-1374: a report whose criteria are decided by the checks and by the AI.
const crit = (id, status, extra = {}) => ({ id, level: "semi", coverage: "partial", checks: [], failures: [], review: [], status, ...extra });
const results = [
  crit("1.1", "validated", { coverage: "full" }),
  crit("3.2", "invalidated", { coverage: "full", failures: [{ state: "home", check: "axe:color-contrast", target: "p", message: "contraste 3:1" }] }),
  crit("8.6", "to_review"),
  crit("6.1", "to_review"),
  crit("10.6", "to_review"),
  crit("4.1", "to_review"),
  crit("13.3", "to_review"),
];
const aiReport = {
  enabled: true,
  model: "claude-sonnet-5-5",
  stats: { elements: 9, judged: 2, cached: 7, usage: { cost_usd: 0.01 } },
  criteria: {
    "8.6": { proposal: "validated", elements: 2, valid: 2, invalid: [], uncertain: 0, uncertain_reasons: [], not_applicable: 0 },
    "6.1": {
      proposal: "invalidated",
      elements: 3,
      valid: 2,
      invalid: [{ state: "home", target: "main > a", name: "Cliquez ici", reason: "Le lien ne dit pas où il mène." }],
      uncertain: 0,
      uncertain_reasons: [],
      not_applicable: 0,
    },
    "10.6": { proposal: "uncertain", elements: 1, valid: 0, invalid: [], uncertain: 1, uncertain_reasons: [{ state: "home", target: "document", reason: "Capture insuffisante." }], not_applicable: 0 },
    "4.1": { proposal: "not_applicable", elements: 2, valid: 0, invalid: [], uncertain: 0, uncertain_reasons: [], not_applicable: 2 },
  },
};

test("MAIR-1374: decide keeps the CI status apart and gates on the final one", () => {
  const decided = decide(results, aiReport, "complete");
  const by = Object.fromEntries(decided.map((c) => [c.id, [c.status, c.decided_by, c.ci_status]]));
  assert.deepEqual(by, {
    "1.1": ["validated", "ci", "validated"],
    "3.2": ["invalidated", "ci", "invalidated"],
    "8.6": ["validated", "ai", "to_review"],
    "6.1": ["invalidated", "ai", "to_review"],
    "10.6": ["to_review", "ai", "to_review"],
    "4.1": ["not_applicable", "ai", "to_review"],
    "13.3": ["not_applicable", "ai", "to_review"],
  });
  const off = decide(results, { enabled: false, reason: "no ANTHROPIC_API_KEY" }, "complete");
  assert.deepEqual(off.filter((c) => c.decided_by === null).map((c) => c.id), ["8.6", "6.1", "10.6", "4.1", "13.3"]);
  assert.equal(computeCompleteRate(off, 60).value, 14.2, "without the AI only the checks approve");
  const ci = decide(results, aiReport, "ci");
  assert.deepEqual(ci.map((c) => c.status), results.map((c) => c.status), "RGAA_RATE=ci keeps the CI statuses");
});

test("MAIR-1374: the summary separates the two parts and lists every AI failure with its explanation", () => {
  const criteria = decide(results, aiReport, "complete");
  const rate = computeCompleteRate(criteria, 60);
  const summary = summarize({
    target: "http://front",
    rate,
    ci_rate: { mode: "ci", ...computeRate(results, 60) },
    complete_rate: rate,
    criteria,
    states: [{ id: "home", reached: true, fingerprint: "a".repeat(64) }],
    undeclared: [],
    ai: aiReport,
  });
  assert.match(summary, /Complete rate \(checks and AI verdicts, the gate\) \*\*40 %\*\* \(2 validated \/ 5\)/);
  assert.match(summary, /CI rate of the checks alone: 50 % \(1 \/ 2\)/);
  assert.match(summary, /### Deterministic part[\s\S]*\| 1\.1 \| validated[\s\S]*\| 3\.2 \| \*\*invalidated\*\*/);
  assert.match(summary, /### AI part[\s\S]*\| 8\.6 \| validated \| 2 \| 2 \| 0/);
  assert.match(summary, /### AI failures\n\n\*\*6\.1\*\*\n\n- `home` · `main > a` « Cliquez ici »: Le lien ne dit pas où il mène\./);
  assert.match(summary, /### AI uncertain verdicts[\s\S]*\*\*10\.6\*\*\n\n- `home`: Capture insuffisante\./);
  assert.match(summary, /\| 13\.3 \| not applicable \| 0 \|[^\n]*nothing to judge on the captured states/);
  assert.match(summary, /### Failures of the checks[\s\S]*contraste 3:1/);
});
