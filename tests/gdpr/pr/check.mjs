// GDPR checklist of a pull request (MAIR-295), run by the `gdpr-pr` reusable workflow.
//
// Usage: node pr/check.mjs <PR body file> <changed files list> <diff file> <inventory.yaml> <report dir> [<inventory path in this repo>]
//
// Exit 0: the question is answered and followed. Exit 1: not answered, or "Yes" without the
// inventory. Exit 2: invalid input. Claude's warning never changes it.
import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import Anthropic from "@anthropic-ai/sdk";
import { aiSettings } from "../contract/ai.mjs";
import { loadCache, reviewPullRequest, saveCache, warning } from "./ai.mjs";
import { parseAnswer, verdict } from "./checklist.mjs";
import { classify } from "./mechanical.mjs";

const code = (text) => `\`${text}\``;

export function summary({ parsed, result, ai, warn, mechanical = null }) {
  if (mechanical?.mechanical) {
    return `## GDPR checklist\n\n**✅ Mechanical PR (MAIR-1248): ${mechanical.kinds.join(", ")} only.** It cannot add, expose or log personal data: the "Personal data" section is not required.\n`;
  }
  const answer = parsed.answer === null ? "not answered" : parsed.answer === "yes" ? "Yes" : "No";
  const lines = ["## GDPR checklist", "", `Personal data: **${answer}**${parsed.answer === "yes" && parsed.inventory ? ` (inventory: ${parsed.inventory})` : ""}.`, ""];
  lines.push(result.ok ? "**✅ The question is answered and followed.**" : "**❌ The checklist is not complete:**", "");
  for (const reason of result.reasons) lines.push(`- ${reason}`);
  if (result.reasons.length > 0) lines.push("");
  lines.push("### AI review (not blocking)", "");
  if (!ai.enabled) lines.push(`Not asked: ${ai.reason}.`);
  else if (ai.error) lines.push(`No review: ${ai.error}.`);
  else if (ai.review) {
    const r = ai.review;
    lines.push(`${code(ai.model)}${ai.cached ? " (cached)" : ""}: ${r.touches_personal_data ? `touches personal data (${r.confidence} confidence)` : "does not touch personal data"}${r.inventory_change_needed ? ", the inventory needs a change" : ""}.${ai.truncated ? " The diff was truncated." : ""}`);
    if (warn) lines.push("", `⚠️ ${warn}.`);
    if (r.findings.length > 0) {
      lines.push("", "| File | Why |", "| --- | --- |");
      for (const f of r.findings.slice(0, 15)) lines.push(`| ${code(f.file)} | ${f.reason.replaceAll("|", "\\|")} |`);
    }
  }
  return `${lines.join("\n")}\n`;
}

// The Anthropic client of the review: bounded so that a slow API cannot outlive the job's 10 min
// (SDK default: 10 min per attempt): 2 attempts of 2 min at most, and REVIEW_DEADLINE_MS over the
// whole request (body reads and retry waits included). The review never decides the check.
export const REVIEW_DEADLINE_MS = 5 * 60_000;
export function clientOptions(env = process.env) {
  const workspace = (env.ANTHROPIC_WORKSPACE_ID ?? "").trim();
  return {
    apiKey: env.ANTHROPIC_API_KEY,
    maxRetries: 1,
    timeout: 120_000,
    ...(workspace ? { defaultHeaders: { "anthropic-workspace-id": workspace } } : {}),
  };
}

export async function main(argv, { env = process.env, client = null, log = console.log, annotate = console.log, deadlineMs = REVIEW_DEADLINE_MS } = {}) {
  const [bodyFile, changedFile, diffFile, inventoryFile, reportDir, inventoryPath] = argv;
  if (!bodyFile || !changedFile || !diffFile || !inventoryFile || !reportDir) {
    console.error("usage: node pr/check.mjs <body> <changed files> <diff> <inventory.yaml> <report dir> [<inventory path in this repo>]");
    return 2;
  }
  for (const file of [bodyFile, changedFile, diffFile, inventoryFile]) {
    if (!existsSync(file)) {
      console.error(`${file}: missing`);
      return 2;
    }
  }
  const parsed = parseAnswer(readFileSync(bodyFile, "utf8"));
  const changedFiles = readFileSync(changedFile, "utf8").split("\n").map((l) => l.trim()).filter(Boolean);
  const diff = readFileSync(diffFile, "utf8");
  // MAIR-1248: a version bump, a regenerated contract or a lockfile is exempt (decided from the diff).
  const mechanical = classify({ changedFiles, diff });
  const result = mechanical.mechanical ? { ok: true, reasons: [] } : verdict(parsed, { changedFiles, inventoryPath: inventoryPath || null });

  const settings = aiSettings(env);
  const ai = { ...settings, review: null, cached: false, error: null, truncated: false };
  let warn = null;
  if (mechanical.mechanical) {
    Object.assign(ai, { enabled: false, reason: "mechanical PR" });
  } else if (settings.enabled) {
    const cache = loadCache(settings.cache);
    const out = await reviewPullRequest({
      client: client ?? new Anthropic(clientOptions(env)),
      model: settings.model,
      inventoryText: readFileSync(inventoryFile, "utf8"),
      diff,
      answer: parsed.answer,
      cache,
      signal: AbortSignal.timeout(deadlineMs),
    });
    Object.assign(ai, out);
    saveCache(settings.cache, cache);
    warn = warning(parsed.answer, ai.review, { inventoryChanged: Boolean(inventoryPath) && changedFiles.includes(inventoryPath) });
  } else if (!env.ANTHROPIC_API_KEY) {
    // A fork pull request gets no secrets: say so where the author looks, not only in the summary.
    annotate("::notice title=GDPR checklist::AI review skipped: no ANTHROPIC_API_KEY (pull requests from a fork get no secrets). The checklist itself still applies.");
  }

  mkdirSync(reportDir, { recursive: true });
  const text = summary({ parsed, result, ai, warn, mechanical });
  writeFileSync(join(reportDir, "summary.md"), text);
  writeFileSync(join(reportDir, "report.json"), `${JSON.stringify({ answer: parsed.answer, inventory: parsed.inventory, mechanical: mechanical.mechanical ? mechanical.kinds : null, ok: result.ok, reasons: result.reasons, ai: { model: ai.model, enabled: ai.enabled, cached: ai.cached, review: ai.review, error: ai.error }, warning: warn }, null, 2)}\n`);
  if (warn) annotate(`::warning title=GDPR checklist::${warn}`);
  for (const reason of result.reasons) annotate(`::error title=GDPR checklist::${reason}`);
  log(text);
  return result.ok ? 0 : 1;
}

if (import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  process.exitCode = await main(process.argv.slice(2));
}
