// Capture and checks against pages with known defects (MAIR-318). Needs the browsers of the
// runner image: run with RGAA_E2E=1 inside it (see the a11y job of lint.yml).
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { captureState } from "./capture.mjs";
import { loadCriteria } from "./criteria.mjs";
import { playState } from "./states.mjs";

const e2e = process.env.RGAA_E2E === "1";

const page = (lang, body, head = "") =>
  `<!doctype html><html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Projets - Mairie 360</title>${head}</head><body>${body}</body></html>`;

// Compliant page. The random id and the date written by the script change at every load:
// normalization and the fixed clock must keep the fingerprint stable.
const GOOD = page(
  "fr",
  `<a href="#main" class="skip">Aller au contenu</a>
  <header><nav aria-label="Principale"><ul><li><a href="/">Accueil</a></li></ul></nav></header>
  <main id="main"><h1>Projets</h1>
    <p id="today"></p>
    <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="Logo de la mairie" width="10" height="10">
    <button><svg aria-hidden="true" width="10" height="10"></svg>Créer</button>
    <label id="lbl">Nom</label><input aria-labelledby="lbl">
  </main>
  <footer><p>Mairie 360</p></footer>
  <script>
    const id = ":r" + Math.random().toString(36).slice(2) + ":";
    const label = document.getElementById("lbl");
    label.id = id;
    document.querySelector("input").setAttribute("aria-labelledby", id);
    document.getElementById("today").textContent = new Date().toISOString();
  </script>`,
  "<style>.skip{position:absolute;left:-999px}.skip:focus{left:0}a:focus,button:focus,input:focus{outline:3px solid #000}</style>",
);

// A form alone on its page, inside main: the keyboard starts in the content, nothing to bypass.
const FORM = page("fr", `<main><h1>Connexion</h1><label for="e">Email</label><input id="e"><button>Se connecter</button></main>`);

// A board of scrollable columns without focusable content: Chromium makes each scroller a Tab stop
// that tabbables() does not count. Not a keyboard trap.
// Lib component markers (MAIR-318): nested names, outermost first, and a closed modal.
const MARKED = page(
  "fr",
  `<main data-m360-component="AccessibleShell"><h1>Projets</h1>
  <button data-m360-component="SaveButton Button">Enregistrer</button>
  <div role="status" data-m360-component=" Toast  ">Enregistré</div></main>
  <div data-m360-component="ConfirmModal Modal" hidden><p>Supprimer ?</p></div>`,
);

const SCROLLERS = page(
  "fr",
  `<main><h1>Tableau</h1>${Array.from({ length: 8 }, (_, i) =>
    `<div style="height:60px;overflow:auto"><p style="height:200px">Colonne ${i + 1}</p></div><button>Carte ${i + 1}</button>`,
  ).join("")}</main>`,
);

const BAD = page(
  "en",
  `<header><a href="/">Accueil</a></header>
  <main><h1>Projets</h1>
    <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" width="10" height="10">
    <svg width="10" height="10"><circle r="4"></circle></svg>
    <p id="dup">a</p><p id="dup">b</p>
    <div style="width:600px">Bloc trop large pour 320 px</div>
    <div style="width:120px;height:20px;overflow:hidden">Texte coupé quand on agrandit la police du document</div>
    <a href="/doc.pdf" target="_blank">Rapport</a>
    <button id="tip">Aide</button><div id="tipbox" hidden>Bulle</div>
    <button id="trap">Piège</button><button>Jamais atteint</button>
    <table><tr><th>Nom</th></tr><tr><td>A</td></tr></table>
  </main>
  <script>
    const tip = document.getElementById("tip"), box = document.getElementById("tipbox");
    tip.addEventListener("mouseenter", () => (box.hidden = false));
    tip.addEventListener("mouseleave", () => (box.hidden = true));
    document.getElementById("trap").addEventListener("keydown", (e) => { if (e.key === "Tab") e.preventDefault(); });
  </script>`,
  "<style>*:focus{outline:none}</style>",
);

// Three ways to show a message after a click: only the second one is announced.
const STATUS = page(
  "fr",
  `<main><h1>Projets</h1>
    <div role="status" id="live"></div>
    <button id="toast">Créer</button><button id="good">Enregistrer</button><button id="plain">Rechercher</button><button id="alert">Valider</button>
  </main>
  <script>
    document.getElementById("toast").onclick = () => {
      const toast = document.createElement("div");
      toast.setAttribute("role", "status");
      toast.textContent = "Projet créé";
      document.querySelector("main").append(toast);
      setTimeout(() => toast.remove(), 200);
    };
    document.getElementById("good").onclick = () => (document.getElementById("live").textContent = "Modifications enregistrées");
    document.getElementById("alert").onclick = () => {
      const alert = document.createElement("p");
      alert.setAttribute("role", "alert");
      alert.textContent = "Email ou mot de passe incorrect.";
      document.querySelector("main").append(alert);
    };
    document.getElementById("plain").onclick = () => {
      const p = document.createElement("p");
      p.textContent = "3 résultats";
      document.querySelector("main").append(p);
    };
  </script>`,
);

// An open modal that lets Tab out (7.1, not a 12.9 trap), a portrait lock (13.9) and a hidden table
// from the host page (Storybook's docs wrapper) that must be ignored.
const MODAL = page(
  "fr",
  `<div hidden class="sb-wrapper"><table><tr><td>docs</td></tr></table></div>
  <main><h1>Utilisateurs</h1><button>Derrière la modale</button>
    <div role="dialog" aria-modal="true" aria-label="Nouvel utilisateur">
      <button>Annuler</button><button>Créer</button>
    </div>
  </main>`,
  "<style>@media (orientation: portrait) { main { display: none; } } button:focus { outline: 3px solid #000; }</style>",
);

const AI_PAGE = page(
  "fr",
  `<main><h1>Projets</h1>
    <img src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACwAAAAAAQABAAACAkQBADs=" alt="IMG_2041.png" width="40" height="40">
    <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="" width="10" height="10">
    <p>Le rapport annuel est disponible. <a href="/rapport.pdf">Cliquez ici</a></p>
    <label for="d">Date</label><input id="d" placeholder="jj/mm/aaaa" value="15/06/2026">
    <label>Service <select><option>Direction générale</option><option>Ressources humaines</option></select></label>
    <button role="switch" aria-checked="false" aria-label="Mode maintenance"></button>
    <button aria-label="Supprimer le projet"><svg aria-hidden="true" width="8" height="8"></svg></button>
    <button aria-label="Sélectionner le 15 juin" style="display:flex;flex-direction:column"><span>Lun</span><span>15</span></button>
    <p>Projet terminé 🎉</p>
  </main>`,
);

// MAIR-1374: data tables whose headers are associated (5.4 title, 5.7 headers), and the same
// tables with each defect.
const TABLES_GOOD = page(
  "fr",
  `<main><h1>Budget</h1>
    <table><caption>Budget par service</caption>
      <tr><td></td><th scope="col">2025</th><th scope="col">2026</th></tr>
      <tr><th scope="row">Voirie</th><td>10</td><td>12</td></tr>
    </table>
    <p id="t2">Agents par site</p>
    <table aria-labelledby="t2">
      <tr><th id="site" scope="col">Site</th><th id="agents" scope="col">Agents</th></tr>
      <tr><th id="nord" colspan="2">Nord</th></tr>
      <tr><td headers="site nord">Mairie</td><td headers="agents nord">40</td></tr>
    </table>
  </main>`,
);
const TABLES_BAD = page(
  "fr",
  `<main><h1>Budget</h1>
    <table><tr><td></td><th>2025</th></tr><tr><th>Voirie</th><td>10</td></tr><caption>Budget</caption></table>
    <table aria-labelledby="missing"><tr><th scope="col">Site</th><th scope="col">Agents</th></tr>
      <tr><td>Mairie</td><th scope="row">Sous-total</th></tr></table>
  </main>`,
);
// MAIR-1374 (13.8): an animation that never stops, even with reduced motion, then the same one next to a
// pause button; one that stops with reduced motion; loading indicators.
const MOVING = (withControl) =>
  page(
    "fr",
    `<main><h1>Actualités</h1><p class="ticker">Fermeture exceptionnelle lundi</p>${withControl ? "<button>Mettre en pause</button>" : ""}<p class="short">Bienvenue</p>
      <p class="float">Illustration</p><span class="spinner" aria-hidden="true">o</span><div role="status"><span class="dot">Chargement</span></div></main>`,
    `<style>@keyframes slide{from{transform:translateX(0)}to{transform:translateX(40px)}} .ticker{animation:slide 2s linear infinite} .short{animation:slide 1s linear 1}
      .spinner,.dot{display:inline-block;animation:slide 1s linear infinite}
      @media (prefers-reduced-motion: no-preference){.float{animation:slide 3s linear infinite}}</style>`,
  );

let server;
let browser;
let criteria;
const target = () => `http://127.0.0.1:${server.address().port}`;

before(async () => {
  if (!e2e) return;
  let flaky = 0;
  server = createServer((request, response) => {
    // Fails its first load, like an upstream timeout of a test stack under load.
    if (new URL(request.url, "http://x").pathname === "/flaky" && flaky++ === 0) {
      response.writeHead(502).end("bad gateway");
      return;
    }
    if (new URL(request.url, "http://x").pathname === "/flaky") {
      response.writeHead(200, { "content-type": "text/html; charset=utf-8" }).end(FORM);
      return;
    }
    const body = { "/good": GOOD, "/bad": BAD, "/status": STATUS, "/modal": MODAL, "/ai": AI_PAGE, "/form": FORM, "/scrollers": SCROLLERS, "/marked": MARKED, "/tables-good": TABLES_GOOD, "/tables-bad": TABLES_BAD, "/moving": MOVING(false), "/moving-control": MOVING(true) }[new URL(request.url, "http://x").pathname];
    response.writeHead(body ? 200 : 404, { "content-type": "text/html; charset=utf-8" }).end(body ?? "");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { chromium } = await import("playwright");
  browser = await chromium.launch();
  criteria = loadCriteria();
});

after(async () => {
  await browser?.close();
  server?.close();
});

const ALL = ["1.1", "1.2", "6.2", "8.2", "8.3", "8.4", "8.5", "9.1", "10.4", "10.7", "10.11", "10.13", "11.1", "12.7", "12.9", "13.2"];

async function capture(route, declared = ALL, steps = [], ai = false) {
  const scope = { target: target(), criteria: declared, states: [] };
  let captured;
  const dir = mkdtempSync(join(tmpdir(), "rgaa-"));
  const result = await playState(browser, scope, { id: route.slice(1), route, steps }, {
    onReached: async (p) => (captured = await captureState(p, { scope, criteria, dir, stateId: route.slice(1), ai })),
  });
  assert.equal(result.reached, true, result.error);
  return { ...captured, dir };
}

const failing = (captured, criterion) =>
  criteria[criterion].checks.flatMap((check) => (captured.checks[check]?.failures ?? []).map((f) => ({ check, ...f })));

test("a compliant page has no failure and a stable fingerprint", { skip: !e2e }, async () => {
  const first = await capture("/good");
  for (const criterion of ALL) assert.deepEqual(failing(first, criterion), [], `criterion ${criterion}`);
  assert.deepEqual(first.undeclared, []);
  const second = await capture("/good");
  assert.equal(second.fingerprint, first.fingerprint, "normalized HTML or aria snapshot changed between runs");
  assert.ok(readFileSync(join(first.dir, "page.html"), "utf8").includes('aria-labelledby="gen-1"'));
  assert.deepEqual(first.files.screenshots, ["desktop.png", "mobile-320.png"]);
});

test("each seeded defect fails its criterion", { skip: !e2e }, async () => {
  const bad = await capture("/bad");
  const expected = {
    "1.1": "axe:image-alt",
    "1.2": "scenario:decorative-svg",
    "8.2": "scenario:duplicate-ids",
    "8.4": "scenario:lang-fr",
    "10.4": "scenario:zoom-200",
    "10.7": "scenario:focus-visible",
    "10.11": "scenario:reflow-320",
    "10.13": "scenario:hover-content",
    "12.7": "scenario:skip-link",
    "12.9": "scenario:keyboard",
    "13.2": "scenario:new-window",
  };
  for (const [criterion, check] of Object.entries(expected)) {
    assert.ok(failing(bad, criterion).some((f) => f.check === check), `${criterion} should fail through ${check}`);
  }
  assert.deepEqual(bad.undeclared.map((u) => u.criterion), ["5.6"]);
});

test("the keyboard walk starts at the top of the page, not where the steps left the focus", { skip: !e2e }, async () => {
  const good = await capture("/good", ALL, [{ fill: { label: "Nom", value: "École" } }]);
  assert.deepEqual(failing(good, "12.7"), [], "the skip link is the first element reached");
});

test("focusable scroll containers are not a keyboard trap", { skip: !e2e }, async () => {
  const board = await capture("/scrollers");
  for (const criterion of ["7.3", "12.8", "12.9"]) assert.deepEqual(failing(board, criterion), [], criterion);
});

test("no skip link is required when the keyboard starts in the main content", { skip: !e2e }, async () => {
  const form = await capture("/form");
  assert.deepEqual(failing(form, "12.7"), []);
});

test("MAIR-318: the capture lists the lib components the state shows", { skip: !e2e }, async () => {
  const marked = await capture("/marked");
  assert.deepEqual(marked.components, ["AccessibleShell", "Button", "SaveButton", "Toast"], "a hidden component (closed modal) is not shown");
  assert.deepEqual((await capture("/good")).components, []);
});

test("run.mjs plays an unreached state once more before failing it", { skip: !e2e }, async () => {
  const { code, report } = await runEngine(`version: 1\ntarget: ${target()}\ncriteria: ["1.1", "8.3", "11.1"]\nstates:\n  - id: flaky\n    route: /flaky\n`);
  assert.equal(code, 0);
  assert.deepEqual([report.states[0].reached, report.states[0].attempts], [true, 2]);
});

test("run.mjs writes the report and fails on undeclared criteria", { skip: !e2e }, async () => {
  const dir = mkdtempSync(join(tmpdir(), "rgaa-run-"));
  writeFileSync(
    join(dir, "rgaa.yaml"),
    `version: 1\ntarget: ${target()}\ncriteria: ["1.1", "8.3"]\nstates:\n  - id: good\n    route: /good\n`,
  );
  // Asynchronous: the page server runs in this process.
  let code = 0;
  try {
    await promisify(execFile)("node", [new URL("./run.mjs", import.meta.url).pathname, join(dir, "rgaa.yaml"), join(dir, "report")]);
  } catch (error) {
    code = error.code;
  }
  // /good has a link and a form field: 6.2 and 11.1 are not declared.
  assert.equal(code, 1);
  const report = JSON.parse(readFileSync(join(dir, "report", "report.json"), "utf8"));
  assert.deepEqual(report.criteria.map((c) => c.id), ["1.1", "8.3"]);
  assert.deepEqual(report.undeclared.map((u) => u.criterion).sort(), ["11.1", "6.2"]);
  assert.match(report.states[0].fingerprint, /^[0-9a-f]{64}$/);
  assert.deepEqual(report.states[0].components, [], "MAIR-318: the lib components each state shows are kept in the report");
  // Both declared criteria have full coverage and pass on /good.
  assert.deepEqual([report.rate.mode, report.rate.value, report.rate.passed], ["complete", 100, true]);
  assert.deepEqual(report.ci_rate, { mode: "ci", validated: 2, invalidated: 0, to_review: 0, value: 100, min: 60, passed: true });
  assert.match(readFileSync(join(dir, "report", "summary.md"), "utf8"), /### Undeclared criteria/);
});

test("status messages: a region inserted with its text fails, a plain text goes to review", { skip: !e2e }, async () => {
  const captured = await capture("/status", ["7.5"], [
    { click: { role: "button", name: "Créer" } },
    { click: { role: "button", name: "Enregistrer" } },
    { click: { role: "button", name: "Rechercher" } },
    { wait_for: { text: "3 résultats" } },
    // An alert inserted with its text is announced (WAI-ARIA): neither a failure nor a review item.
    { click: { role: "button", name: "Valider" } },
    { wait_for: { text: "Email ou mot de passe incorrect." } },
  ]);
  const { failures, review } = captured.checks["scenario:status-messages"];
  // The toast removed itself before the capture: it is still reported.
  assert.deepEqual(failures.map((f) => f.message), [
    'live region inserted with its message, so it is not announced (after step 1): "Projet créé"',
  ]);
  assert.deepEqual(review.map((r) => r.message), [
    'text appeared after step 3 outside any live region (status message?): "3 résultats"',
  ]);
});

test("a modal that lets the focus out fails 7.1, not as a keyboard trap", { skip: !e2e }, async () => {
  const captured = await capture("/modal", ["5.4", "7.1", "12.9", "13.9"]);
  const ids = (criterion) => failing(captured, criterion).map((f) => f.check);
  assert.ok(ids("7.1").includes("scenario:modal-focus"), "modal-focus should fail");
  assert.deepEqual(ids("12.9"), [], "leaving the modal is not a keyboard trap");
  assert.deepEqual(ids("5.4"), [], "the hidden table must be ignored");
  assert.ok(ids("13.9").includes("scenario:orientation"), "portrait lock should fail 13.9");
});

async function runEngine(scopeYaml, env = {}) {
  const dir = mkdtempSync(join(tmpdir(), "rgaa-run-"));
  writeFileSync(join(dir, "rgaa.yaml"), scopeYaml);
  let code = 0;
  try {
    await promisify(execFile)("node", [new URL("./run.mjs", import.meta.url).pathname, join(dir, "rgaa.yaml"), join(dir, "report")], {
      env: { ...process.env, ...env },
    });
  } catch (error) {
    code = error.code;
  }
  const reportFile = join(dir, "report", "report.json");
  return { code, report: JSON.parse(readFileSync(reportFile, "utf8")) };
}

test("the rate gate fails the run below the minimum", { skip: !e2e }, async () => {
  // On /bad: 1.1 fails (image without alt); 6.2, 8.3 and 8.5 pass with full coverage; 5.6 has a
  // partial coverage and goes to review. CI rate = 3 / 4 = 75 %. Without the AI (no key here), 5.6 has
  // no verdict and is not approved: complete rate = 3 / 5 = 60 % (MAIR-1374).
  const scopeYaml = `version: 1\ntarget: ${target()}\ncriteria: ["1.1", "5.6", "6.2", "8.3", "8.5"]\nstates:\n  - id: bad\n    route: /bad\n`;
  const noKey = { ANTHROPIC_API_KEY: "" };
  const passing = await runEngine(scopeYaml, noKey);
  assert.equal(passing.code, 0);
  assert.deepEqual(passing.report.ci_rate, { mode: "ci", validated: 3, invalidated: 1, to_review: 1, value: 75, min: 60, passed: true });
  assert.deepEqual(
    [passing.report.rate.mode, passing.report.rate.value, passing.report.rate.to_review, passing.report.rate.passed],
    ["complete", 60, 1, true],
  );
  assert.deepEqual(
    Object.fromEntries(passing.report.criteria.map((c) => [c.id, [c.status, c.decided_by]])),
    { "1.1": ["invalidated", "ci"], "5.6": ["to_review", null], "6.2": ["validated", "ci"], "8.3": ["validated", "ci"], "8.5": ["validated", "ci"] },
  );
  assert.ok(passing.report.criteria.find((c) => c.id === "5.6").why, "a criterion the checks do not decide says why");
  const failing = await runEngine(scopeYaml, { ...noKey, RGAA_MIN_RATE: "70" });
  assert.equal(failing.code, 3);
  assert.equal(failing.report.rate.passed, false);
  const ci = await runEngine(scopeYaml, { ...noKey, RGAA_MIN_RATE: "70", RGAA_RATE: "ci" });
  assert.equal(ci.code, 0, "RGAA_RATE=ci gates on the CI rate (75 %)");
  assert.equal(ci.report.rate.mode, "ci");
});

test("extracts the elements of the AI criteria, with a screenshot for images", { skip: !e2e }, async () => {
  const declared = ["1.1", "1.3", "6.1", "6.2", "11.1", "11.2", "11.9", "13.5"];
  const { aiItems } = await capture("/ai", declared, [], true);
  const of = (criterion) => aiItems.filter((i) => i.criterion === criterion);
  assert.deepEqual(of("1.3").map((i) => i.name), ["IMG_2041.png"], "decorative images (alt empty) are left to 1.2");
  assert.ok(of("1.3")[0].image?.length > 0, "a screenshot of the image is attached");
  assert.deepEqual(of("6.1").map((i) => i.name), ["Cliquez ici"]);
  assert.match(of("6.1")[0].context, /rapport annuel/);
  assert.deepEqual(of("11.2").map((i) => [i.name, i.placeholder]), [["Date", "jj/mm/aaaa"], ["Service", ""], ["Mode maintenance", ""]]);
  assert.deepEqual(of("11.9").map((i) => i.name), ["Mode maintenance", "Supprimer le projet", "Sélectionner le 15 juin"]);
  assert.match(of("11.9")[2].visible_text, /^Lun\s+15$/, "rendered text keeps the separation between blocks");
  assert.ok(aiItems.every((i) => !i.html.includes("data-rgaa-ai")), "the extraction marker never reaches the html");
  assert.ok(of("11.2").every((i) => !/\svalue=/.test(i.html)), "the value of a field (data) is not judged");
  assert.deepEqual(of("13.5").map((i) => i.text), ["Projet terminé 🎉"]);
  const again = await capture("/ai", declared, [], true);
  assert.deepEqual(again.aiItems.map((i) => i.fingerprint), aiItems.map((i) => i.fingerprint), "stable fingerprints");
});

test("MAIR-320: page-level criteria get one item per state, 3.1 with the page screenshot", { skip: !e2e }, async () => {
  const declared = ["1.1", "3.1", "6.2", "7.4", "9.1", "11.1", "11.3"];
  const { aiItems } = await capture("/ai", declared, [], true);
  const one = (criterion) => {
    const items = aiItems.filter((i) => i.criterion === criterion);
    assert.equal(items.length, 1, `one ${criterion} item`);
    return items[0];
  };
  assert.deepEqual(one("9.1").headings, [{ level: 1, text: "Projets" }]);
  assert.deepEqual(one("11.3").fields.map((f) => f.name), ["Date", "Service", "Mode maintenance"]);
  assert.deepEqual(one("7.4").controls.map((c) => [c.name, c.type, c.in_form]), [["Service", "select", false], ["Mode maintenance", "switch", false]]);
  const page = one("3.1");
  assert.equal(page.image_type, "image/jpeg");
  assert.ok(page.image.length > 0, "the page screenshot is attached");
  assert.match(page.aria, /heading "Projets" \[level=1\]/);
  assert.match(page.markup, /^[0-9a-f]{64}$/);
  const again = await capture("/ai", declared, [], true);
  assert.deepEqual(again.aiItems.map((i) => i.fingerprint), aiItems.map((i) => i.fingerprint), "a page that did not change is never judged again");
});

test("MAIR-1374: 5.4 and 5.7 decide the association of titles and headers of data tables", { skip: !e2e }, async () => {
  const good = await capture("/tables-good", ["5.4", "5.6", "5.7"]);
  assert.deepEqual(failing(good, "5.4"), []);
  assert.deepEqual(failing(good, "5.7"), [], "column, row and partial headers are associated");
  const bad = await capture("/tables-bad", ["5.4", "5.6", "5.7"]);
  assert.deepEqual(failing(bad, "5.4").map((f) => f.message), [
    "the <caption> of a data table must be its first child",
    "aria-labelledby of a data table references no element with text",
  ]);
  assert.deepEqual(failing(bad, "5.7").filter((f) => f.check === "scenario:header-association").map((f) => f.message), [
    "header cell without a unique id, a scope nor a role rowheader / columnheader",
    "header cell without a unique id, a scope nor a role rowheader / columnheader",
    "header of part of the table only: no scope nor role rowheader / columnheader, use an id and headers",
  ]);
});

test("MAIR-1374: 13.8 fails a never-ending animation and leaves one with a pause control to review", { skip: !e2e }, async () => {
  const moving = await capture("/moving", ["13.8"]);
  assert.deepEqual(failing(moving, "13.8").map((f) => [f.target, f.message]), [
    ["body > main > p:nth-of-type(1)", "animation that never stops with no way to pause it, even with reduced motion"],
  ], "the spinner and the status dot are loading indicators");
  assert.deepEqual(moving.checks["scenario:moving-content"].review.map((r) => r.target), ["body > main > p:nth-of-type(3)"], "stops with reduced motion: review");
  const controlled = await capture("/moving-control", ["13.8"]);
  assert.deepEqual(failing(controlled, "13.8"), []);
  assert.equal(controlled.checks["scenario:moving-content"].review.length, 2);
  const still = await capture("/good", ["13.8"]);
  assert.deepEqual(still.checks["scenario:moving-content"], { failures: [], review: [] }, "the context keeps reducing motion afterwards");
});

test("MAIR-1374: the page review gets one item per remaining criterion, with the findings of the checks", { skip: !e2e }, async () => {
  const declared = ["1.1", "1.3", "5.4", "6.2", "8.6", "10.6", "11.1", "11.13", "13.8"];
  const { aiItems } = await capture("/ai", declared, [], true);
  const review = aiItems.filter((i) => i.kind === "review");
  assert.deepEqual(review.map((i) => i.criterion), ["8.6", "10.6", "11.13"], "full criteria without findings and element kinds are left out");
  const [first] = review;
  assert.ok(review.every((i) => i.page === first.page), "the items share the snapshot of the state");
  assert.match(first.page.aria, /heading "Projets" \[level=1\]/);
  assert.equal(first.page.image_type, "image/jpeg");
  assert.ok(first.page.image.length > 0);
  assert.deepEqual(first.page.inventory.fields.map((f) => f.name), ["Date", "Service"]);
  assert.equal(first.ask, criteria["8.6"].ask);
  assert.ok(review.every((i) => /^[0-9a-f]{64}$/.test(i.fingerprint)));
  const again = await capture("/ai", declared, [], true);
  assert.deepEqual(again.aiItems.filter((i) => i.kind === "review").map((i) => i.fingerprint), review.map((i) => i.fingerprint), "an unchanged page keeps its verdicts");
});
