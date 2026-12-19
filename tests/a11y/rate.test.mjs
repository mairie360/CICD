import { test } from "node:test";
import assert from "node:assert/strict";
import { DEFAULT_MIN_RATE, computeCompleteRate, computeRate, criterionStatus, finalStatus, minRate, rateMode } from "./rate.mjs";

const criterion = (coverage, failures = 0, review = 0) => ({
  coverage,
  failures: Array.from({ length: failures }, () => ({})),
  review: Array.from({ length: review }, () => ({})),
});

test("a failure invalidates a criterion whatever its coverage", () => {
  for (const coverage of ["full", "partial", "none"]) assert.equal(criterionStatus(criterion(coverage, 1)), "invalidated");
});

test("only a full coverage without anything to review validates a criterion", () => {
  assert.equal(criterionStatus(criterion("full")), "validated");
  assert.equal(criterionStatus(criterion("full", 0, 1)), "to_review");
  assert.equal(criterionStatus(criterion("partial")), "to_review");
  assert.equal(criterionStatus(criterion("none")), "to_review");
});

test("the CI rate counts the decided criteria only", () => {
  const statuses = ["validated", "validated", "validated", "invalidated", "to_review", "to_review"];
  const rate = computeRate(statuses.map((status) => ({ status })), 60);
  assert.deepEqual(rate, { validated: 3, invalidated: 1, to_review: 2, value: 75, min: 60, passed: true });
  assert.equal(computeRate(statuses.map((status) => ({ status })), 80).passed, false);
});

test("rounds to one decimal and passes when nothing is decided", () => {
  assert.equal(computeRate([{ status: "validated" }, { status: "validated" }, { status: "invalidated" }], 60).value, 66.7);
  assert.deepEqual(computeRate([{ status: "to_review" }], 60), { validated: 0, invalidated: 0, to_review: 1, value: null, min: 60, passed: true });
});

test("the threshold defaults to 60 % and can be overridden", () => {
  assert.equal(DEFAULT_MIN_RATE, 60);
  assert.equal(minRate({}), 60);
  assert.equal(minRate({ RGAA_MIN_RATE: "" }), 60);
  assert.equal(minRate({ RGAA_MIN_RATE: "75" }), 75);
  assert.throws(() => minRate({ RGAA_MIN_RATE: "120" }), /between 0 and 100/);
  assert.throws(() => minRate({ RGAA_MIN_RATE: "abc" }), /between 0 and 100/);
});

test("MAIR-1374: the checks decide first, then the AI; without a verdict a criterion is not approved", () => {
  assert.deepEqual(finalStatus({ status: "invalidated" }, { proposal: "validated" }, true), { status: "invalidated", decided_by: "ci" });
  assert.deepEqual(finalStatus({ status: "validated" }, undefined, false), { status: "validated", decided_by: "ci" });
  assert.deepEqual(finalStatus({ status: "to_review" }, { proposal: "validated" }, true), { status: "validated", decided_by: "ai" });
  assert.deepEqual(finalStatus({ status: "to_review" }, { proposal: "invalidated" }, true), { status: "invalidated", decided_by: "ai" });
  assert.deepEqual(finalStatus({ status: "to_review" }, { proposal: "uncertain" }, true), { status: "to_review", decided_by: "ai" });
  assert.deepEqual(finalStatus({ status: "to_review" }, { proposal: "not_applicable" }, true), { status: "not_applicable", decided_by: "ai" });
  assert.deepEqual(finalStatus({ status: "to_review" }, undefined, true), { status: "not_applicable", decided_by: "ai" }, "nothing extracted on any state");
  assert.deepEqual(finalStatus({ status: "to_review" }, undefined, false), { status: "to_review", decided_by: null });
});

test("MAIR-1374: the complete rate counts every applicable criterion, only validated approves", () => {
  const c = (status, decided_by) => ({ status, decided_by });
  const rate = computeCompleteRate(
    [c("validated", "ci"), c("validated", "ai"), c("invalidated", "ai"), c("to_review", "ai"), c("to_review", null), c("not_applicable", "ai")],
    100,
  );
  assert.deepEqual(rate, {
    mode: "complete",
    validated: 2,
    invalidated: 1,
    to_review: 2,
    not_applicable: 1,
    decided_by_ci: 1,
    decided_by_ai: 3,
    value: 40,
    min: 100,
    passed: false,
  });
  assert.equal(computeCompleteRate([c("validated", "ci"), c("validated", "ai"), c("to_review", "ai")], 66.6).value, 66.6, "rounded down");
  assert.equal(computeCompleteRate([c("validated", "ci"), c("not_applicable", "ai")], 100).passed, true);
  assert.equal(computeCompleteRate([c("not_applicable", "ai")], 100).value, null);
});

test("MAIR-1374: the gate is the complete rate unless RGAA_RATE=ci", () => {
  assert.equal(rateMode({}), "complete");
  assert.equal(rateMode({ RGAA_RATE: "CI" }), "ci");
  assert.throws(() => rateMode({ RGAA_RATE: "audit" }), /complete" or "ci/);
});
