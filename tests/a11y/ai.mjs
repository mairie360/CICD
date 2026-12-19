// AI part of the RGAA rate (MAIR-320, MAIR-1374). Claude judges the extracted elements, and the page
// review judges every other criterion the checks do not decide, one request per page. Verdicts are
// cached by fingerprint: only new or changed elements are sent, plus the elements found invalid at
// another revision of the code (RGAA_REVISION). The verdicts per criterion enter the complete rate
// (rate.mjs): only `valid` approves a criterion.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import Anthropic from "@anthropic-ai/sdk";
import { CONTEXT_FREE } from "./extract.mjs";
import { betaZodOutputFormat } from "@anthropic-ai/sdk/helpers/beta/zod";
import { z } from "zod";

export const DEFAULT_MODEL = "claude-sonnet-5-5";
const BATCH_SIZE = 15;
// Page-level criteria send a whole page per item: smaller batches (3.1 carries a screenshot).
const BATCH_SIZES = { "3.1": 1, "7.4": 4, "9.1": 4, "11.3": 1 };
const CONCURRENCY = 3;

// Models that accept the server-side refusal fallback in its "default" form.
const FALLBACK_MODELS = new Set(["claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"]);

// USD per million tokens, for the cost line of the report (other models: tokens only).
const PRICES = {
  "claude-sonnet-5-5": { input: 2, output: 10, cache_read: 0.2, cache_write: 2.5 },
  "claude-opus-5-5": { input: 4, output: 20, cache_read: 0.2, cache_write: 5 },
  "claude-haiku-4-5": { input: 1, output: 5, cache_read: 0.1, cache_write: 1.25 },
};

const COMMON = `You assist the RGAA 4.1.2 accessibility reviewer of Mairie 360, a French municipal web platform.
You receive elements extracted from rendered pages (or component stories), as JSON, and judge each one
for ONE criterion only. Judge from the element, its accessible name and its surrounding text; do not
assume anything that is not given. Answer "valid" when the element complies, "invalid" when it clearly
does not, "uncertain" when the information given is not enough to decide. The interface is in French:
names in French are expected. Ignore technical attributes the user never perceives (id, data-*,
class). Judge identical elements identically. Write each reason in French, in one short sentence of at
most 20 words, naming what is wrong or what makes it compliant. Return exactly one verdict per element id.`;

// Criteria judged on a whole page (MAIR-320): the item describes the page, not one element.
const PAGE_COMMON = `You assist the RGAA 4.1.2 accessibility reviewer of Mairie 360, a French municipal web platform.
You receive, as JSON, one item per page (or per set of pages) of the interface, and judge each item for
ONE criterion only, on the whole page it describes. Judge only from what is given; do not assume
anything that is not given. Answer "valid" when the page complies, "invalid" when it clearly does not,
"uncertain" when the information given is not enough to decide. The interface is in French. Write
each reason in French, in one short sentence of at most 25 words, naming the element at fault or what
makes the page compliant. Return exactly one verdict per item id.`;

export const PROMPTS = {
  "3.1": `${PAGE_COMMON}
Criterion 3.1: on each page, is information never conveyed by colour alone? Each item gives the page
title, its ARIA snapshot (the text and roles assistive technologies get) and a screenshot (its top
part when "truncated" is true), labelled with the item id. Invalid: a status, priority, error,
required field, selected item, chart series or link shown only by a colour, with nothing in the text,
an icon shape, a pattern or the accessible name that carries the same information. Colours that
repeat information given otherwise are valid.`,
  "7.4": `${PAGE_COMMON}
Criterion 7.4: for each script that starts a change of context (a new page, a submitted form, a
moved focus, a substantially changed content) when the user changes a control, is the user warned
beforehand or in control of it? Each item lists the page's selectable controls (lists, choices,
switches) with their name, whether they sit in a form with a submit button and their description.
Invalid only when a name or description clearly states that changing the control navigates or
submits by itself without a warning (e.g. a list named "Aller à la page" outside any form with no
button). Filters and settings that update content in place, and controls in a form submitted by a
button, are valid. Answer "uncertain" when nothing given lets you decide.`,
  "9.1": `${PAGE_COMMON}
Criterion 9.1: on each page, is the information structured by an appropriate use of headings? Each
item gives the page title and its visible headings in document order, with their level. Invalid: no
heading at all on a page with content, no level-1 heading, a heading text that does not describe the
section it opens (empty, "Titre", a sentence of body text), headings used for styling, a level that
skips an intermediate level in a way that breaks the outline. One level-1 heading naming the page,
then sections, is the expected shape.`,
  "11.3": `${PAGE_COMMON}
Criterion 11.3: in each form, is each label of a field that has the same function, and is repeated
on a page or across a set of pages, consistent? The single item lists every distinct field of the
set of pages: label, type and autocomplete. Invalid: two fields with the same function (same
autocomplete, or obviously the same data such as an email or a last name) labelled differently
across pages ("Courriel" here, "Adresse e-mail" there; "Nom" and "Nom de famille"). Fields of
different functions may have different labels.`,

  "1.3": `${COMMON}
Criterion 1.3: is the text alternative of each informative image relevant? The "name" is the alt (or
accessible name). A screenshot of the image is attached when available, labelled with the element id.
Invalid: file names, "image", "icon", "logo" alone when the logo carries a name, text that does not
describe what the image conveys in its context, an avatar alt that is not the person's name.`,
  "6.1": `${COMMON}
Criterion 6.1: is each link explicit? A link is explicit when its name alone, or its name together with
its context (the surrounding text given), lets the user know where it leads or what it does.
Invalid: "cliquez ici", "en savoir plus", "voir", "lien" without context that disambiguates them; a link
opening a file or a new window should say so.`,
  "11.2": `${COMMON}
Criterion 11.2: is the label of each form field relevant? Judge only the relevance of an existing
label: a field with no label at all is "valid" here (it is judged by criterion 11.1). The label must let
the user know what to enter. The expected format is judged by criterion 11.10, not here, and the value
the field holds is never given: do not judge it. Invalid: generic labels ("champ", "texte", "input"), a
label that does not match the field's type or purpose.`,
  "11.9": `${COMMON}
Criterion 11.9: is the accessible name of each button relevant? It must describe the action. When the
button shows a visible label, the accessible name must contain that label; containment ignores case,
punctuation and position ("Modèle terminé" contains "Terminé"). Exceptions, which are valid:
- a trigger of a list or menu (popup "listbox", "menu", "true"): its visible text is the selected value,
  not a label; the name must identify the field or the menu (e.g. "Filtrer par rôle" showing "Tous les
  rôles" is valid);
- a whole card or calendar entry made clickable: the name may summarize it (title, date) without
  repeating every visible detail.
Invalid: empty names, "bouton", placeholder names, a name that does not match the action, an
icon-only button whose name does not say what it does, a name that leaves out the visible label of a
regular button.`,
  "13.5": `${COMMON}
Criterion 13.5: does each cryptic content (emoji, symbol, ASCII art) have an alternative where needed?
Valid: decorative symbols hidden from assistive technologies (aria_hidden true); common symbols whose
spoken name carries the meaning in their sentence (→ between two values, ©, •, ✓ next to a label);
symbols already explained by the text next to them. Invalid: an emoji or symbol whose meaning is
lost when read aloud and that has no aria-label, role="img" name or equivalent text.`,
  "13.6": `${COMMON}
Criterion 13.6: for each cryptic content that has an explicit alternative (aria-label, role="img" name,
title), is that alternative relevant, i.e. does it convey the meaning of the symbol? Elements without
an explicit alternative are "valid" here: whether they need one is judged by criterion 13.5.`,
};

// The page review (MAIR-1374): every remaining criterion of one page in one request.
export const REVIEW_PROMPT = `You assist the RGAA 4.1.2 accessibility reviewer of Mairie 360, a French municipal web platform.
You receive ONE page of the interface (or one component story) and a list of RGAA criteria, and judge
the page for each criterion separately. The page is given as JSON: its title, its ARIA snapshot (the text,
roles, names and states assistive technologies get; it may be truncated), short inventories (form
fields, links to documents, frames, media, tables, language changes), and a screenshot of its top part.
Each criterion comes with its question and, when the automated checks left items to review on this
page, the "findings" to take into account. Judge only from what is given; do not assume anything that
is not given. For each criterion answer:
- "valid" when the page complies;
- "invalid" when it clearly does not: name the element at fault;
- "not_applicable" when the page has no content the criterion is about (no media for a media
  criterion, no form for a form criterion, no table for a table criterion);
- "uncertain" when what is given is not enough to decide (behaviour you cannot observe in a still
  capture, content cut from the snapshot).
The interface is in French. Write each reason in French, in one or two short sentences of at most 35
words in all, naming what is wrong or what makes the page compliant. Return exactly one verdict per
criterion id.`;

const ReviewVerdicts = z.object({
  verdicts: z.array(
    z.object({
      criterion: z.string(),
      verdict: z.enum(["valid", "invalid", "uncertain", "not_applicable"]),
      reason: z.string(),
    }),
  ),
});

const Verdicts = z.object({
  verdicts: z.array(
    z.object({
      id: z.string(),
      verdict: z.enum(["valid", "invalid", "uncertain"]),
      reason: z.string(),
    }),
  ),
});

export function aiSettings(env = process.env) {
  const disabled = (env.RGAA_AI ?? "").trim().toLowerCase() === "off";
  const cache = (env.RGAA_AI_CACHE ?? "").trim() || (existsSync("/ai-cache") ? "/ai-cache/verdicts.json" : "");
  return {
    enabled: !disabled && Boolean(env.ANTHROPIC_API_KEY),
    reason: disabled ? "disabled by RGAA_AI=off" : env.ANTHROPIC_API_KEY ? null : "no ANTHROPIC_API_KEY",
    model: (env.RGAA_AI_MODEL ?? "").trim() || DEFAULT_MODEL,
    cache,
    // Commit of the code under test: an invalid verdict judged at another revision is judged again.
    revision: (env.RGAA_REVISION ?? "").trim(),
  };
}

export function loadCache(file) {
  if (!file || !existsSync(file)) return { version: 1, verdicts: {} };
  try {
    const cache = JSON.parse(readFileSync(file, "utf8"));
    return cache?.version === 1 && cache.verdicts ? cache : { version: 1, verdicts: {} };
  } catch {
    return { version: 1, verdicts: {} };
  }
}

export function saveCache(file, cache) {
  if (!file) return;
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, `${JSON.stringify(cache)}\n`);
}

// What the model sees of an item: no fingerprint, target or screenshot bytes.
// The context is not sent for the criteria judged without it (it is not in their fingerprint either):
// a cached verdict must not depend on the neighbours of the first occurrence, and nearby controls
// misled the model ("Effacer" judged against the "Exporter CSV" next to it).
function describe(item, id) {
  const { fingerprint, target, index, image, image_type, markup, state, kind, criterion, page, ...fields } = item;
  if (CONTEXT_FREE.has(criterion)) delete fields.context;
  return { id, ...fields };
}

// Elements differing only by numbers (calendar days and slots: "Sélectionner le 15 Juin 2026 à
// 10:00") are sorted next to each other so that they share a batch and get the same verdict.
const shape = (item) => `${item.name}|${item.visible_text ?? ""}|${item.html}`.replace(/\d+/g, "#");

function requestFor(model, criterion, batch) {
  const content = [{ type: "text", text: JSON.stringify(batch.map(({ id, item }) => describe(item, id))) }];
  for (const { id, item } of batch) {
    if (!item.image) continue;
    content.push({ type: "text", text: `Screenshot of element ${id}:` });
    content.push({ type: "image", source: { type: "base64", media_type: item.image_type ?? "image/png", data: item.image } });
  }
  return {
    model,
    max_tokens: 8000,
    output_config: { effort: "low", format: betaZodOutputFormat(Verdicts) },
    // Same system prompt for every batch of a criterion: cached after the first request.
    system: [{ type: "text", text: PROMPTS[criterion], cache_control: { type: "ephemeral" } }],
    messages: [{ role: "user", content }],
    ...(FALLBACK_MODELS.has(model) ? { betas: ["server-side-fallback-2026-07-01"], fallbacks: "default" } : {}),
  };
}

// One page, every criterion of it still to judge.
function reviewRequestFor(model, page, items) {
  const payload = {
    page: { title: page.title, truncated: page.truncated, aria: page.aria, ...page.inventory },
    criteria: items.map((item) => ({ id: item.criterion, question: item.ask, ...(item.findings.length ? { findings: item.findings } : {}) })),
  };
  const content = [{ type: "text", text: JSON.stringify(payload) }];
  if (page.image) {
    content.push({ type: "text", text: "Screenshot of the page:" });
    content.push({ type: "image", source: { type: "base64", media_type: page.image_type ?? "image/jpeg", data: page.image } });
  }
  return {
    model,
    max_tokens: 16000,
    output_config: { effort: "low", format: betaZodOutputFormat(ReviewVerdicts) },
    system: [{ type: "text", text: REVIEW_PROMPT, cache_control: { type: "ephemeral" } }],
    messages: [{ role: "user", content }],
    ...(FALLBACK_MODELS.has(model) ? { betas: ["server-side-fallback-2026-07-01"], fallbacks: "default" } : {}),
  };
}

async function judgeReview(client, model, batch, usage) {
  const uncertain = (reason) => batch.map(({ id }) => ({ id, verdict: "uncertain", reason }));
  try {
    const response = await client.beta.messages.parse(reviewRequestFor(model, batch[0].item.page, batch.map(({ item }) => item)));
    addUsage(usage, response.usage, model);
    if (response.stop_reason === "refusal") return uncertain(`refus du modèle (${response.stop_details?.category ?? "sans catégorie"})`);
    if (response.stop_reason === "max_tokens") return uncertain("réponse du modèle tronquée");
    const byCriterion = new Map((response.parsed_output?.verdicts ?? []).map((v) => [v.criterion, v]));
    return batch.map(({ id, item }) => {
      const v = byCriterion.get(item.criterion);
      return v ? { id, verdict: v.verdict, reason: v.reason } : { id, verdict: "uncertain", reason: "pas de verdict renvoyé pour ce critère" };
    });
  } catch (error) {
    if (error instanceof Anthropic.AuthenticationError || error instanceof Anthropic.PermissionDeniedError) throw error;
    if (error instanceof Anthropic.APIError) {
      usage.errors = (usage.errors ?? 0) + 1;
      usage.last_error = `${error.status ?? "network"}: ${error.error?.error?.message ?? error.message}`.slice(0, 300);
      return uncertain(`erreur de l'API (${error.status ?? "réseau"})`);
    }
    throw error;
  }
}

// A cached verdict is reused, unless it is invalid and was judged at another revision of the code
// (a false negative must not stick for ever); a run on the same revision makes no request.
export function needsJudging(cached, revision) {
  if (!cached) return true;
  return cached.verdict === "invalid" && Boolean(revision) && cached.revision !== revision;
}

function addUsage(total, usage, model) {
  for (const key of ["input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"]) {
    total[key] = (total[key] ?? 0) + (usage?.[key] ?? 0);
  }
  const price = PRICES[model];
  if (price) {
    total.cost_usd =
      Math.round(
        ((total.cost_usd ?? 0) +
          ((usage?.input_tokens ?? 0) * price.input +
            (usage?.output_tokens ?? 0) * price.output +
            (usage?.cache_read_input_tokens ?? 0) * price.cache_read +
            (usage?.cache_creation_input_tokens ?? 0) * price.cache_write) /
            1e6) *
          10000,
      ) / 10000;
  }
}

async function judgeBatch(client, model, criterion, batch, usage) {
  const uncertain = (reason) => batch.map(({ id }) => ({ id, verdict: "uncertain", reason }));
  try {
    const response = await client.beta.messages.parse(requestFor(model, criterion, batch));
    addUsage(usage, response.usage, model);
    if (response.stop_reason === "refusal") return uncertain(`refus du modèle (${response.stop_details?.category ?? "sans catégorie"})`);
    if (response.stop_reason === "max_tokens") return uncertain("réponse du modèle tronquée");
    const byId = new Map((response.parsed_output?.verdicts ?? []).map((v) => [v.id, v]));
    return batch.map(({ id }) => byId.get(id) ?? { id, verdict: "uncertain", reason: "pas de verdict renvoyé pour cet élément" });
  } catch (error) {
    if (error instanceof Anthropic.AuthenticationError || error instanceof Anthropic.PermissionDeniedError) throw error;
    if (error instanceof Anthropic.APIError) {
      usage.errors = (usage.errors ?? 0) + 1;
      usage.last_error = `${error.status ?? "network"}: ${error.error?.error?.message ?? error.message}`.slice(0, 300);
      return uncertain(`erreur de l'API (${error.status ?? "réseau"})`);
    }
    throw error;
  }
}

// `items`: extracted items, possibly repeated across states. Returns verdicts by fingerprint and the
// run statistics; the cache object is updated in place.
export async function judge(items, { client, model, cache, revision = "" }) {
  const unique = new Map();
  for (const item of items) if (!unique.has(item.fingerprint)) unique.set(item.fingerprint, item);
  const todo = [...unique.values()].filter((item) => needsJudging(cache.verdicts[item.fingerprint], revision));

  const batches = [];
  // Page review: one request per page (by digest: two states rendering the same page share it).
  const pages = new Map();
  for (const item of todo.filter((i) => i.kind === "review")) {
    const list = pages.get(item.page.digest) ?? [];
    list.push(item);
    pages.set(item.page.digest, list);
  }
  for (const list of pages.values()) {
    batches.push({ review: true, batch: list.map((item, k) => ({ id: `c${k + 1}`, item })) });
  }
  for (const criterion of Object.keys(PROMPTS)) {
    // Similar elements in the same batch: they get consistent verdicts.
    const list = todo
      .filter((item) => item.criterion === criterion)
      .sort((a, b) => shape(a).localeCompare(shape(b)) || `${a.name}|${a.html}`.localeCompare(`${b.name}|${b.html}`));
    const size = BATCH_SIZES[criterion] ?? BATCH_SIZE;
    for (let i = 0; i < list.length; i += size) {
      batches.push({ criterion, batch: list.slice(i, i + size).map((item, k) => ({ id: `e${i + k + 1}`, item })) });
    }
  }

  const usage = {};
  let next = 0;
  const worker = async () => {
    while (next < batches.length) {
      const { criterion, batch, review } = batches[next];
      next += 1;
      const verdicts = review ? await judgeReview(client, model, batch, usage) : await judgeBatch(client, model, criterion, batch, usage);
      verdicts.forEach((verdict, k) => {
        const { item } = batch[k];
        // Uncertain answers caused by an error are not cached: they are retried at the next run.
        if (/^(erreur|refus|réponse du modèle tronquée)/.test(verdict.reason)) return;
        cache.verdicts[item.fingerprint] = {
          verdict: verdict.verdict,
          reason: verdict.reason,
          model,
          criterion: item.criterion,
          ...(revision ? { revision } : {}),
        };
      });
      batch.forEach(({ item }, k) => (item.verdict = verdicts[k]));
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, batches.length) }, worker));
  // Every request failed: a configuration problem (key, workspace, model name), not the content.
  // Reported as a pre-audit failure instead of hundreds of silent "uncertain" verdicts.
  if (batches.length > 0 && usage.errors === batches.length) {
    throw new Error(`every AI request failed (${usage.last_error})`);
  }

  const verdicts = {};
  for (const [fingerprint, item] of unique) {
    verdicts[fingerprint] = cache.verdicts[fingerprint] ?? { ...item.verdict, model };
  }
  return {
    verdicts,
    stats: { elements: unique.size, judged: todo.length, cached: unique.size - todo.length, requests: batches.length, usage },
  };
}

// Per AI criterion: its verdict. Any invalid element (or page) invalidates the criterion; it is
// validated only when every element is valid (pages with nothing to judge left out); not applicable
// when every page says so. `uncertain` lists why, like `invalid`: both count as not approved.
export function proposals(items, verdicts) {
  const out = {};
  for (const item of items) {
    const verdict = verdicts[item.fingerprint];
    if (!verdict) continue;
    const entry = (out[item.criterion] ??= { elements: 0, valid: 0, invalid: [], uncertain: 0, uncertain_reasons: [], not_applicable: 0, seen: new Set() });
    if (entry.seen.has(item.fingerprint)) continue;
    entry.seen.add(item.fingerprint);
    entry.elements += 1;
    const found = { state: item.state, target: item.target, html: item.html, name: item.name, reason: verdict.reason };
    if (verdict.verdict === "valid") entry.valid += 1;
    else if (verdict.verdict === "not_applicable") entry.not_applicable += 1;
    else if (verdict.verdict === "uncertain") {
      entry.uncertain += 1;
      if (entry.uncertain_reasons.length < 20) entry.uncertain_reasons.push(found);
    } else entry.invalid.push(found);
  }
  for (const entry of Object.values(out)) {
    delete entry.seen;
    entry.proposal =
      entry.invalid.length > 0
        ? "invalidated"
        : entry.uncertain > 0
          ? "uncertain"
          : entry.valid > 0
            ? "validated"
            : "not_applicable";
  }
  return out;
}

// Every judged element, once per (fingerprint, state), for the reviewer form of the n8n chain
// (MAIR-298) and for checking the verdicts: no screenshot, the html excerpt is enough.
export function elements(items, verdicts) {
  const seen = new Set();
  return items
    .filter((item) => verdicts[item.fingerprint] && !seen.has(`${item.fingerprint}|${item.state}`) && seen.add(`${item.fingerprint}|${item.state}`))
    .map(({ fingerprint, criterion, state, target, html, name }) => ({
      fingerprint,
      criterion,
      state,
      target,
      name,
      html,
      verdict: verdicts[fingerprint].verdict,
      reason: verdicts[fingerprint].reason,
    }));
}

// ANTHROPIC_WORKSPACE_ID: needed when the API key is not scoped to a workspace (the API then
// answers 400 "must include the anthropic-workspace-id header").
export function createClient(env = process.env) {
  const workspace = (env.ANTHROPIC_WORKSPACE_ID ?? "").trim();
  return new Anthropic({ maxRetries: 4, ...(workspace ? { defaultHeaders: { "anthropic-workspace-id": workspace } } : {}) });
}
