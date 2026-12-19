// Official RGAA rate of the automated checks and the dev -> staging gate (MAIR-319).
//
// Boolean and unweighted: a criterion is validated only if every check passes on every element
// of every state. The CI rate only counts the criteria the automated checks decide:
//   - invalidated: a check failed (a failure is certain, whatever the coverage);
//   - validated:   coverage full, no failure and nothing left to review;
//   - to_review:   anything else (partial or no coverage, axe "incomplete", scenario error). These
//                  go to the RGAA reviewer in the n8n chain (MAIR-298) and are not in the CI rate.
// CI rate = validated / (validated + invalidated).
//
// Complete rate (MAIR-1374), the gate by default: every applicable criterion gets a final status,
// from the checks when they decide it, from the AI verdict otherwise (ai.mjs):
//   - validated:      the checks validate it, or no check failed and the AI finds every element valid;
//   - invalidated:    a check failed, or the AI finds an element invalid;
//   - to_review:      the AI is uncertain, or there is no AI verdict (AI off or failed);
//   - not_applicable: the AI finds nothing the criterion is about on any state (left out of the rate).
// Complete rate = validated / (validated + invalidated + to_review), rounded down to one decimal:
// only `valid` approves a criterion. RGAA_RATE=ci gates on the CI rate instead.

export const DEFAULT_MIN_RATE = 60;

export function criterionStatus(criterion) {
  if (criterion.failures.length > 0) return "invalidated";
  if (criterion.coverage === "full" && criterion.review.length === 0) return "validated";
  return "to_review";
}

// RGAA_MIN_RATE (percent, 0-100) overrides the default; an empty value keeps it.
export function minRate(env = process.env) {
  const raw = (env.RGAA_MIN_RATE ?? "").trim();
  if (raw === "") return DEFAULT_MIN_RATE;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0 || value > 100) {
    throw new Error(`RGAA_MIN_RATE must be a percentage between 0 and 100, got "${raw}"`);
  }
  return value;
}

// The gate: `complete` (default) or `ci`.
export function rateMode(env = process.env) {
  const raw = (env.RGAA_RATE ?? "").trim().toLowerCase();
  if (raw === "" || raw === "complete") return "complete";
  if (raw === "ci") return "ci";
  throw new Error(`RGAA_RATE must be "complete" or "ci", got "${raw}"`);
}

// Final status of a criterion: `criterion` carries the CI `status`, `ai` is its entry of proposals()
// (undefined when the AI judged nothing for it), `aiRan` whether the AI part ran to the end.
export function finalStatus(criterion, ai, aiRan) {
  if (criterion.status !== "to_review") return { status: criterion.status, decided_by: "ci" };
  if (ai) {
    const status = { validated: "validated", invalidated: "invalidated", uncertain: "to_review", not_applicable: "not_applicable" }[ai.proposal];
    return { status, decided_by: "ai" };
  }
  // The AI ran and nothing was extracted for this criterion on any state: nothing it is about.
  if (aiRan) return { status: "not_applicable", decided_by: "ai" };
  return { status: "to_review", decided_by: null };
}

export function computeCompleteRate(criteria, min) {
  const count = (status) => criteria.filter((c) => c.status === status).length;
  const validated = count("validated");
  const invalidated = count("invalidated");
  const toReview = count("to_review");
  const counted = validated + invalidated + toReview;
  const value = counted === 0 ? null : Math.floor((validated / counted) * 1000) / 10;
  return {
    mode: "complete",
    validated,
    invalidated,
    to_review: toReview,
    not_applicable: count("not_applicable"),
    decided_by_ci: criteria.filter((c) => c.decided_by === "ci" && c.status !== "not_applicable").length,
    decided_by_ai: criteria.filter((c) => c.decided_by === "ai" && c.status !== "not_applicable").length,
    value,
    min,
    passed: value === null || value >= min,
  };
}

// `criteria` carry a `status`. With no decided criterion there is nothing to gate: the rate is
// null and the gate passes (every criterion goes to the reviewer).
export function computeRate(criteria, min) {
  const count = (status) => criteria.filter((c) => c.status === status).length;
  const validated = count("validated");
  const invalidated = count("invalidated");
  const decided = validated + invalidated;
  const value = decided === 0 ? null : Math.round((validated / decided) * 1000) / 10;
  return { validated, invalidated, to_review: count("to_review"), value, min, passed: value === null || value >= min };
}
