#!/usr/bin/env node
// RGAA engine entry point (MAIR-317), run in the runner container of the consumer's
// accessibility stack:
//
//   node run.mjs <rgaa.yaml> <report dir>
//
// Plays every state of the scope, captures and checks it (MAIR-318), and writes in <report dir>:
//   report.json        target, per-criterion results (failures, items to review), states with
//                      their snapshot fingerprint, elements of undeclared criteria
//   summary.md         appended to the job summary by the workflow
//   states/<id>/       page.html (normalized), aria.yml, desktop.png, mobile-320.png, checks.json
//   failures/<id>.png  states that could not be reached
// Exit codes: 0 every state reached and the rate gate passed, 1 a state failed or an element needs
// a criterion rgaa.yaml does not declare, 2 invalid rgaa.yaml / RGAA_MIN_RATE or engine error,
// 3 the gating rate is below RGAA_MIN_RATE (default 60 %, MAIR-319): the complete rate (checks + AI
// verdicts, MAIR-1374) unless RGAA_RATE=ci (see rate.mjs).
export const EXIT = { ok: 0, failed: 1, invalid: 2, below_rate: 3 };
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";
import { aiSettings, createClient, elements, judge, loadCache, proposals, saveCache } from "./ai.mjs";
import { mergeSiteItems } from "./extract.mjs";
import { captureState } from "./capture.mjs";
import { aggregate, loadCriteria } from "./criteria.mjs";
import { computeCompleteRate, computeRate, criterionStatus, finalStatus, minRate, rateMode } from "./rate.mjs";
import { playState } from "./states.mjs";
import { loadScope } from "./validate.mjs";

export const REPORT_VERSION = 2;
export const DEFAULT_CONCURRENCY = 4;
export const MAX_ATTEMPTS = 2;

// RGAA_CONCURRENCY: states played at the same time (default 4, the vCPUs of a GitHub runner).
export function parallelism(env = process.env) {
  const raw = (env.RGAA_CONCURRENCY ?? "").trim();
  if (raw === "") return DEFAULT_CONCURRENCY;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > 16) {
    throw new Error(`RGAA_CONCURRENCY must be an integer between 1 and 16, got "${raw}"`);
  }
  return value;
}

// Runs `fn` on every item with at most `limit` at once; results keep the order of `items`.
export async function mapLimit(items, limit, fn) {
  const results = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const index = next;
      next += 1;
      results[index] = await fn(items[index], index);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return results;
}

const cell = (text) => String(text).replaceAll("|", "\\|").replaceAll("\n", " ");
const short = (text, max = 160) => (String(text).length > max ? `${String(text).slice(0, max - 1)}…` : String(text));
const STATUS = { validated: "validated", invalidated: "**invalidated**", to_review: "not approved", not_applicable: "not applicable" };

function rateLine(rate) {
  if (rate.value === null) return `nothing to gate (minimum ${rate.min} %)`;
  const counted = rate.mode === "complete" ? rate.validated + rate.invalidated + rate.to_review : rate.validated + rate.invalidated;
  return `**${rate.value} %** (${rate.validated} validated / ${counted}), minimum ${rate.min} %: ${rate.passed ? "passed" : "**below the minimum**"}`;
}

export function summarize(report) {
  const failed = report.states.filter((s) => !s.reached);
  const { rate, ci_rate: ci, complete_rate: complete } = report;
  const lines = [
    "## RGAA accessibility",
    "",
    rate.mode === "complete"
      ? `Complete rate (checks and AI verdicts, the gate) ${rateLine(rate)}. ${rate.decided_by_ci} criteria decided by the checks, ${rate.decided_by_ai} by the AI, ${rate.to_review} not approved (AI uncertain or no verdict), ${rate.not_applicable} not applicable.`
      : `CI rate (the gate, RGAA_RATE=ci) ${rateLine(rate)}. Complete rate: ${complete.value === null ? "n/a" : `${complete.value} %`}.`,
    "",
    `CI rate of the checks alone: ${ci.value === null ? "nothing decided" : `${ci.value} % (${ci.validated} / ${ci.validated + ci.invalidated})`}.`,
    "",
    `Target \`${report.target}\`: ${report.states.length - failed.length}/${report.states.length} state(s) reached, ` +
      `${report.criteria.length} applicable criteria.`,
    "",
    "| State | Result | Fingerprint |",
    "| --- | --- | --- |",
    ...report.states.map((s) =>
      s.reached
        ? `| \`${s.id}\` | reached | \`${s.fingerprint.slice(0, 12)}\` |`
        : `| \`${s.id}\` | **failed**${s.failed_step === undefined ? "" : ` at step ${s.failed_step + 1}`}: ${cell(s.error)} | |`,
    ),
  ];
  if (report.undeclared.length > 0) {
    lines.push("", "### Undeclared criteria", "", "| Criterion | State | Element | Problem |", "| --- | --- | --- | --- |");
    for (const u of report.undeclared) lines.push(`| ${u.criterion} | \`${u.state}\` | \`${cell(u.target)}\` | ${cell(u.message)} |`);
  }

  const byCi = report.criteria.filter((c) => c.decided_by === "ci");
  lines.push("", "### Deterministic part (decided by the checks)", "", "| Criterion | Status | Level | Coverage | Failures | To review |", "| --- | --- | --- | --- | --- | --- |");
  for (const c of byCi) lines.push(`| ${c.id} | ${STATUS[c.status]} | ${c.level} | ${c.coverage} | ${c.failures.length || ""} | ${c.review.length || ""} |`);

  const byAi = report.criteria.filter((c) => c.decided_by === "ai");
  const ai = report.ai ?? {};
  if (ai.enabled && !ai.error) {
    const cost = ai.stats.usage.cost_usd === undefined ? "" : `, ~$${ai.stats.usage.cost_usd}`;
    lines.push(
      "",
      "### AI part (decided by the AI)",
      "",
      `Model \`${ai.model}\`: ${ai.stats.elements} elements and pages, ${ai.stats.judged} judged, ${ai.stats.cached} from the cache${cost}. Only \`valid\` approves a criterion.`,
      "",
      "| Criterion | Status | Judged | Valid | Invalid | Uncertain | Not applicable | Explanation |",
      "| --- | --- | --- | --- | --- | --- | --- | --- |",
    );
    for (const c of byAi) {
      const a = c.ai ?? { elements: 0, valid: 0, invalid: [], uncertain: 0, not_applicable: 0 };
      const why = a.invalid[0]?.reason ?? a.uncertain_reasons?.[0]?.reason ?? (c.status === "not_applicable" && !c.ai ? "nothing to judge on the captured states" : "");
      lines.push(`| ${c.id} | ${STATUS[c.status]} | ${a.elements} | ${a.valid} | ${a.invalid.length} | ${a.uncertain} | ${a.not_applicable} | ${cell(short(why))} |`);
    }
  } else {
    lines.push("", "### AI part", "", ai.error ? `The AI part failed: ${cell(ai.error)}.` : `The AI part did not run: ${cell(ai.reason ?? "disabled")}.`);
  }
  const undecided = report.criteria.filter((c) => c.decided_by === null);
  if (undecided.length > 0) {
    lines.push("", `Without a verdict (not approved): ${undecided.map((c) => c.id).join(", ")}.`);
  }

  const aiFailing = byAi.filter((c) => c.ai?.invalid.length > 0);
  if (aiFailing.length > 0) {
    lines.push("", "### AI failures", "");
    for (const c of aiFailing) {
      lines.push(`**${c.id}**`, "");
      for (const f of c.ai.invalid) {
        const where = f.target === "document" ? `\`${f.state}\`` : `\`${f.state}\` · \`${cell(f.target)}\`${f.name ? ` « ${cell(short(f.name, 80))} »` : ""}`;
        lines.push(`- ${where}: ${cell(f.reason)}`);
      }
      lines.push("");
    }
  }
  const aiUncertain = byAi.filter((c) => c.status === "to_review" && c.ai?.uncertain_reasons?.length > 0);
  if (aiUncertain.length > 0) {
    lines.push("", "### AI uncertain verdicts (first 5 per criterion)", "");
    for (const c of aiUncertain) {
      lines.push(`**${c.id}**`, "");
      for (const f of c.ai.uncertain_reasons.slice(0, 5)) lines.push(`- \`${f.state}\`${f.target === "document" ? "" : ` · \`${cell(f.target)}\``}: ${cell(f.reason)}`);
      lines.push("");
    }
  }
  const failing = report.criteria.filter((c) => c.failures.length > 0);
  if (failing.length > 0) {
    lines.push("", "### Failures of the checks (first 5 per criterion)", "");
    for (const c of failing) {
      lines.push(`**${c.id}**`, "");
      for (const f of c.failures.slice(0, 5)) lines.push(`- \`${f.state}\` · ${f.check} · \`${cell(f.target)}\`: ${cell(f.message)}`);
      if (c.failures.length > 5) lines.push(`- … ${c.failures.length - 5} more in report.json`);
      lines.push("");
    }
  }
  return `${lines.join("\n")}\n`;
}

// AI part (MAIR-320, MAIR-1374): verdicts per criterion, which the complete rate counts. Skipped
// without an API key; an error is reported and leaves the criteria it would decide not approved.
async function aiPart(ai, items) {
  if (!ai.enabled) {
    console.log(`AI part skipped: ${ai.reason}`);
    return { enabled: false, reason: ai.reason };
  }
  const cache = loadCache(ai.cache);
  try {
    const { verdicts, stats } = await judge(items, { client: createClient(), model: ai.model, cache, revision: ai.revision });
    saveCache(ai.cache, cache);
    const cost = stats.usage.cost_usd === undefined ? "" : `, ~$${stats.usage.cost_usd}`;
    console.log(`AI part (${ai.model}): ${stats.elements} elements and pages, ${stats.judged} judged, ${stats.cached} from the cache${cost}`);
    return {
      enabled: true,
      model: ai.model,
      cache: ai.cache || null,
      revision: ai.revision || null,
      stats,
      criteria: proposals(items, verdicts),
      elements: elements(items, verdicts),
    };
  } catch (error) {
    saveCache(ai.cache, cache);
    console.log(`::warning title=RGAA AI::the AI part failed, its criteria are not approved: ${error.message.split("\n")[0]}`);
    return { enabled: true, model: ai.model, error: error.message.split("\n")[0] };
  }
}

// Final statuses (MAIR-1374): `status` is the gating one (the complete one, or the CI one with
// RGAA_RATE=ci), `ci_status` the one of the checks alone.
export function decide(results, aiReport, mode) {
  const aiRan = Boolean(aiReport.enabled && !aiReport.error);
  return results.map((c) => {
    const entry = aiRan ? aiReport.criteria?.[c.id] : undefined;
    const final = finalStatus(c, entry, aiRan);
    const out = { ...c, ci_status: c.status, ...(entry ? { ai: entry } : {}) };
    return mode === "complete" ? { ...out, ...final } : { ...out, decided_by: c.status === "to_review" ? null : "ci" };
  });
}

async function main([scopeFile, reportDir]) {
  if (!scopeFile || !reportDir) {
    console.error("usage: node run.mjs <rgaa.yaml> <report dir>");
    return EXIT.invalid;
  }
  let scope;
  let min;
  try {
    scope = loadScope(scopeFile);
  } catch (error) {
    for (const detail of error.details ?? [error.message]) console.log(`::error file=rgaa.yaml::${detail}`);
    return EXIT.invalid;
  }
  let mode;
  try {
    min = minRate();
    mode = rateMode();
  } catch (error) {
    console.log(`::error title=RGAA::${error.message}`);
    return EXIT.invalid;
  }
  let concurrency;
  try {
    concurrency = parallelism();
  } catch (error) {
    console.log(`::error title=RGAA::${error.message}`);
    return 2;
  }

  const criteria = loadCriteria();
  const ai = aiSettings();
  const aiItems = [];
  const stateOrder = new Map(scope.states.map((state, i) => [state.id, i]));
  mkdirSync(join(reportDir, "failures"), { recursive: true });
  const browser = await chromium.launch();
  const states = [];
  const undeclared = [];
  try {
    // States run in parallel, each in its own browser context, then are reported in scope order
    // (undeclared items too), so the report does not depend on the scheduling.
    const playOne = async (state) => {
      const dir = join(reportDir, "states", state.id);
      const found = [];
      // A state that cannot be reached is played once more: a test stack under parallel load can
      // fail a request now and then (an upstream timeout), which is not a verdict on the page.
      let result;
      for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
        result = await playState(browser, scope, state, {
          onReached: async (page, res) => {
            const capture = await captureState(page, { scope, criteria, dir, stateId: state.id, ai: ai.enabled });
            aiItems.push(...capture.aiItems.map((item) => ({ ...item, order: stateOrder.get(state.id) })));
            writeFileSync(join(dir, "checks.json"), `${JSON.stringify(capture.checks, null, 2)}\n`);
            res.fingerprint = capture.fingerprint;
            res.files = Object.fromEntries(
              Object.entries(capture.files).map(([k, v]) => [k, Array.isArray(v) ? v.map((f) => `states/${state.id}/${f}`) : `states/${state.id}/${v}`]),
            );
            res.checks = capture.checks;
            res.components = capture.components;
            found.push(...capture.undeclared.map((u) => ({ state: state.id, ...u })));
          },
          onFailure: (page) => page.screenshot({ path: join(reportDir, "failures", `${state.id}.png`), fullPage: true }),
        });
        result.attempts = attempt;
        if (result.reached) break;
        if (attempt < MAX_ATTEMPTS) console.log(`retry  ${state.id}: ${result.error}`);
      }
      if (result.reached) rmSync(join(reportDir, "failures", `${state.id}.png`), { force: true });
      console.log(`${result.reached ? "ok    " : "FAILED"} ${state.id}${result.error ? `: ${result.error}` : ""}`);
      return { result, found };
    };
    const results = await mapLimit(scope.states, concurrency, playOne);
    for (const { result, found } of results) {
      states.push(result);
      undeclared.push(...found);
    }
  } finally {
    await browser.close();
  }

  const results = aggregate(scope, criteria, states).map((c) => ({ ...c, status: criterionStatus(c) }));
  // States finish in any order (parallel runs): the report follows the scope order.
  const criterionOrder = new Map(scope.criteria.map((id, i) => [id, i]));
  aiItems.sort((a, b) => a.order - b.order || criterionOrder.get(a.criterion) - criterionOrder.get(b.criterion) || a.index - b.index);
  // 11.3 is judged on the labels of every state together (MAIR-320).
  const aiReport = await aiPart(ai, mergeSiteItems(aiItems.map(({ order, ...item }) => item)));
  const decided = decide(results, aiReport, mode);
  const ciRate = { mode: "ci", ...computeRate(results, min) };
  const completeRate = computeCompleteRate(mode === "complete" ? decided : decide(results, aiReport, "complete"), min);
  const report = {
    version: REPORT_VERSION,
    target: scope.target,
    rate: mode === "complete" ? completeRate : ciRate,
    ci_rate: ciRate,
    complete_rate: completeRate,
    criteria: decided.map((c) => (criteria[c.id].why ? { ...c, why: criteria[c.id].why } : c)),
    states: states.map(({ checks, ...rest }) => rest),
    undeclared,
    ...(scope.components ? { components: scope.components } : {}),
    ai: aiReport,
  };
  writeFileSync(join(reportDir, "report.json"), `${JSON.stringify(report, null, 2)}\n`);
  writeFileSync(join(reportDir, "summary.md"), summarize(report));
  for (const u of undeclared) console.log(`::error title=RGAA::${u.state}: ${u.message} (${u.target})`);
  const { rate } = report;
  const label = rate.mode === "complete" ? "Complete rate" : "CI rate";
  console.log(`${label}: ${rate.value === null ? "nothing to gate" : `${rate.value} %`} (minimum ${rate.min} %)`);
  if (!states.every((s) => s.reached) || undeclared.length > 0) return EXIT.failed;
  if (!rate.passed) {
    const notApproved = rate.mode === "complete" ? `, ${rate.to_review} not approved` : "";
    console.log(`::error title=RGAA::${label} ${rate.value} % is below the minimum of ${rate.min} %: ${rate.invalidated} criteria invalidated${notApproved}, see the job summary`);
    return EXIT.below_rate;
  }
  return EXIT.ok;
}

if (process.argv[1]?.endsWith("run.mjs")) {
  main(process.argv.slice(2)).then(
    (code) => process.exit(code),
    (error) => {
      console.error(error);
      process.exit(2);
    },
  );
}
