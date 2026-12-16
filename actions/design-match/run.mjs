#!/usr/bin/env node
/**
 * MAIR-1390: compares the rendering of a front with the frames of its artifact.
 *   node run.mjs --plan <design-match.json> --out <dir> [--mode informative|blocking]
 *     [--max-pixel-ratio 0.02] [--max-text-mismatches 0] [--frames <id>,<id>] [--artifact-name <name>]
 * The front (and its simulated server) must already answer at the plan's `baseUrl`. The artifact copy (the
 * plan's `artifact` folder, relative to the plan) is served by this script. Writes into <dir>:
 * `results.json`, `summary.md`, and per frame `<slug>/artifact.png`, `front.png`, `diff.png`,
 * `side-by-side.png`, `measures.json`. Exit 0 / 1 (blocking mode over the threshold) / 2 (invalid input).
 */
import { createServer } from 'node:http';
import { mkdirSync, readFileSync, writeFileSync, existsSync, statSync } from 'node:fs';
import { dirname, extname, join, resolve, normalize, sep } from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

import { ContractError, readMaquette, readPlan } from './contract.mjs';
import { captureArtifactFrame, captureFrontFrame } from './capture.mjs';
import { comparePixels, compareTexts, compareVariables } from './compare.mjs';
import { MODES, summary, verdict } from './report.mjs';

const require = createRequire(import.meta.url);
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };

export function parseArgs(argv) {
  const options = { mode: 'informative', maxPixelRatio: 0.02, maxTextMismatches: 0, frames: null, artifactName: null };
  for (let i = 0; i < argv.length; i += 1) {
    const [name, value] = [argv[i], argv[i + 1]];
    if (name === '--plan') { options.plan = value; i += 1; } else if (name === '--out') { options.out = value; i += 1; }
    else if (name === '--mode') { options.mode = value; i += 1; } else if (name === '--max-pixel-ratio') { options.maxPixelRatio = Number(value); i += 1; }
    else if (name === '--max-text-mismatches') { options.maxTextMismatches = Number(value); i += 1; } else if (name === '--frames') { options.frames = value ? value.split(',').map(s => s.trim()).filter(Boolean) : null; i += 1; }
    else if (name === '--artifact-name') { options.artifactName = value; i += 1; } else throw new ContractError(`unknown option ${name}`);
  }
  if (!options.plan || !options.out) throw new ContractError('--plan and --out are required');
  if (!MODES.includes(options.mode)) throw new ContractError(`--mode must be one of ${MODES.join(', ')}`);
  if (!(options.maxPixelRatio >= 0 && options.maxPixelRatio <= 1)) throw new ContractError('--max-pixel-ratio must be between 0 and 1');
  if (!(Number.isInteger(options.maxTextMismatches) && options.maxTextMismatches >= 0)) throw new ContractError('--max-text-mismatches must be a positive integer');
  return options;
}

/** Static server of the artifact copy on 127.0.0.1 (no path outside the folder). */
const REFERENCE_DRIVER = fileURLToPath(new URL('./reference/driver.js', import.meta.url));
const MAQUETTE_SCRIPTS = '<script src="maquette/frames.js"></script><script src="maquette/driver.js"></script>';

/**
 * Serves the artifact copy. `maquette/driver.js` is the reference driver when the copy has none: the driver is
 * the same in every artifact, so a front's repository need not hold its own copy (a security scanner of the
 * front would otherwise scan the engine's code there). With `inject` (plan `inject: true`), an artifact page that
 * does not load the frame mode gets it right after <body>: `maquette/frames.js` of the copy and the driver. The
 * copy itself stays the artifact's files, untouched; the artifact adopts the frame mode at its next validation.
 */
export function serveFolder(folder, { inject = false } = {}) {
  const root = resolve(folder);
  const server = createServer((request, response) => {
    const path = decodeURIComponent(new URL(request.url, 'http://x').pathname);
    let file = normalize(join(root, path === '/' ? 'index.html' : path));
    if (path === '/maquette/driver.js' && !existsSync(file)) file = REFERENCE_DRIVER;
    else if (!file.startsWith(root + sep) || !existsSync(file) || !statSync(file).isFile()) { response.writeHead(404); response.end(); return; }
    let body = readFileSync(file);
    if (inject && extname(file) === '.html') {
      const html = body.toString('utf8');
      if (!html.includes('maquette/driver.js')) body = Buffer.from(html.replace(/<body\b[^>]*>/i, match => match + MAQUETTE_SCRIPTS));
    }
    response.writeHead(200, { 'content-type': TYPES[extname(file)] ?? 'application/octet-stream', 'cache-control': 'no-store' });
    response.end(body);
  });
  return new Promise(ok => server.listen(0, '127.0.0.1', () => ok({ url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise(done => server.close(done)) })));
}

const slug = id => id.normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^\w-]+/g, '_');

/**
 * Session cookies minted by the simulated server at start (`plan.cookiesUrl`): a front whose guard reads the
 * token's expiry needs a JWT, which is never written in the front's repository.
 */
async function fetchCookies(url) {
  let response;
  try { response = await fetch(url); } catch (error) { throw new Error(`cookiesUrl ${url} does not answer (${error.message})`); }
  if (!response.ok) throw new Error(`cookiesUrl ${url} answered ${response.status}`);
  const cookies = await response.json().catch(() => null);
  if (!Array.isArray(cookies) || cookies.some(cookie => typeof cookie?.name !== 'string' || typeof cookie?.value !== 'string'
    || (cookie.secure !== undefined && typeof cookie.secure !== 'boolean'))) {
    throw new Error(`cookiesUrl ${url} must answer a list of { name, value, path?, secure? }`);
  }
  return cookies.map(({ name, value, path, secure }) => ({ name, value, path, secure }));
}

export async function main(argv = process.argv.slice(2)) {
  let options; let plan; let contract;
  try {
    options = parseArgs(argv);
    const planFile = resolve(options.plan);
    plan = readPlan(readFileSync(planFile, 'utf8'));
    const artifactDir = resolve(dirname(planFile), plan.artifact);
    const framesFile = join(artifactDir, 'maquette', 'frames.js');
    if (!existsSync(framesFile)) throw new ContractError(`${framesFile} is missing: the artifact copy declares no frame`);
    contract = readMaquette(readFileSync(framesFile, 'utf8'));
    plan.artifactDir = artifactDir;
  } catch (error) {
    if (error instanceof ContractError || error.code === 'ENOENT') { console.error(`design-match: ${error.message}`); return 2; }
    throw error;
  }
  try {
    if (plan.cookiesUrl) plan.cookies = [...plan.cookies, ...await fetchCookies(plan.cookiesUrl)];
  } catch (error) {
    console.error(`design-match: ${error.message}`);
    return 2;
  }
  const out = resolve(options.out);
  mkdirSync(out, { recursive: true });
  const { chromium } = require('playwright');
  const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});
  const artifactServer = await serveFolder(plan.artifactDir, { inject: plan.inject });
  const results = [];
  try {
    const frames = contract.maquette.frames.filter(frame => !options.frames || options.frames.includes(frame.id));
    for (const frame of frames) {
      const entry = plan.frames[frame.id];
      const result = { id: frame.id, title: frame.title ?? null };
      results.push(result);
      if (!entry) { result.unmapped = true; continue; }
      if (entry.skip) { result.skipped = entry.skip; continue; }
      console.log(`design-match: ${frame.id}`);
      // One frame at a time: the simulated server holds one scenario, and runs must be reproducible.
      const artifact = await captureArtifactFrame(browser, { artifactUrl: artifactServer.url, contract, frame }).catch(error => ({ error: error.message })); // eslint-disable-line no-await-in-loop
      if (artifact.error) { result.artifactError = artifact.error; continue; }
      const front = await captureFrontFrame(browser, { plan, contract, frame, entry }).catch(error => ({ error: error.message })); // eslint-disable-line no-await-in-loop
      if (front.error) { result.frontError = front.error; continue; }
      const folder = join(out, slug(frame.id));
      mkdirSync(folder, { recursive: true });
      const pixels = comparePixels(artifact.png, front.png);
      writeFileSync(join(folder, 'artifact.png'), artifact.png);
      writeFileSync(join(folder, 'front.png'), front.png);
      writeFileSync(join(folder, 'diff.png'), pixels.diff);
      writeFileSync(join(folder, 'side-by-side.png'), pixels.sideBySide);
      result.pixels = { pixels: pixels.pixels, ratio: pixels.ratio, size: pixels.size };
      result.texts = compareTexts(artifact.texts, front.texts);
      result.variables = compareVariables(artifact.variables, front.variables);
      if (front.warnings) result.frontWarnings = front.warnings;
      writeFileSync(join(folder, 'measures.json'), `${JSON.stringify({ id: frame.id, artifact: { region: artifact.region, texts: artifact.texts }, front: { region: front.region, texts: front.texts }, comparison: result.texts, warnings: front.warnings ?? [] }, null, 2)}\n`);
    }
  } finally {
    await artifactServer.close();
    await browser.close();
  }
  const decision = verdict(results, options);
  const markdown = summary({ results, contract, options, verdict: decision, artifactName: options.artifactName });
  writeFileSync(join(out, 'summary.md'), markdown);
  writeFileSync(join(out, 'results.json'), `${JSON.stringify({ artifact: { version: contract.version, schema: contract.schema, warnings: contract.warnings }, options: { mode: options.mode, maxPixelRatio: options.maxPixelRatio, maxTextMismatches: options.maxTextMismatches }, verdict: decision, frames: results }, null, 2)}\n`);
  if (process.env.GITHUB_STEP_SUMMARY) writeFileSync(process.env.GITHUB_STEP_SUMMARY, markdown, { flag: 'a' });
  console.log(markdown);
  return decision.pass ? 0 : 1;
}

if (import.meta.url === `file://${process.argv[1]}`) process.exitCode = await main();
