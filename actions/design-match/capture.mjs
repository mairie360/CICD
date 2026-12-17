/**
 * MAIR-1390: captures one frame on each side.
 * - Artifact: the page of the frame's screen is opened with `window.name = m360-frame:<id>`; the artifact's own
 *   maquette/driver.js replays the frame and posts `resize` (the viewport grows) then `ready` / `error` with
 *   the region to capture.
 * - Front: the page of the frame's route is opened in the state the plan gives (scenario of the simulated
 *   server, cookies, steps), with the artifact's viewport, clock and motion settings; page-runtime.js settles
 *   it like the driver does.
 * Both sides are measured the same way (page-runtime.js `measure`, `variables`).
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { contextCookie } from './contract.mjs';

const RUNTIME = readFileSync(fileURLToPath(new URL('./page-runtime.js', import.meta.url)), 'utf8');
const FRAME_TIMEOUT = 60_000;

/** Motion, caret and scrollbars off; the given selectors hidden (simulation controls, front banners). */
const freezeCss = hide => '*,*::before,*::after{animation-duration:.001s!important;animation-delay:0s!important;animation-iteration-count:1!important;'
  + 'transition-duration:.001s!important;transition-delay:0s!important;caret-color:transparent!important;scroll-behavior:auto!important}'
  + 'html{scrollbar-width:none}::-webkit-scrollbar{display:none}'
  + (hide.length ? `${hide.join(',')}{display:none!important}` : '');

async function newContext(browser, maquette, plan) {
  return browser.newContext({
    viewport: { width: maquette.width, height: maquette.height },
    deviceScaleFactor: 1,
    locale: plan?.locale ?? 'fr-FR',
    timezoneId: plan?.timezone ?? 'Europe/Paris',
    reducedMotion: 'reduce',
    colorScheme: 'light',
  });
}

async function finish(page, region) {
  const shot = await page.screenshot({ clip: { x: region.x, y: region.y, width: Math.max(1, region.w), height: Math.max(1, region.h) }, animations: 'disabled', caret: 'hide' });
  const texts = await page.evaluate(r => window.__designMatch.measure(r), region);
  const variables = await page.evaluate(() => window.__designMatch.variables());
  return { png: shot, texts, variables, region };
}

/** Captures an artifact frame served from `artifactUrl` (static copy of the artifact). */
export async function captureArtifactFrame(browser, { artifactUrl, contract, frame }) {
  const { maquette } = contract;
  const screen = contract.screens.get(frame.id.split('/')[0]);
  const context = await newContext(browser, maquette, null);
  const page = await context.newPage();
  try {
    await page.addInitScript(({ id, runtime }) => {
      window.name = `m360-frame:${id}`;
      window.__designMatchMessages = [];
      window.addEventListener('message', event => { if (event.data && event.data.m360Frame) window.__designMatchMessages.push(event.data); });
      (0, eval)(runtime);
    }, { id: frame.id, runtime: RUNTIME });
    await page.goto(`${artifactUrl}/${encodeURI(screen.file)}`, { waitUntil: 'load', timeout: FRAME_TIMEOUT });
    const deadline = Date.now() + FRAME_TIMEOUT;
    let seen = 0;
    for (;;) {
      if (Date.now() > deadline) return { error: 'the artifact driver never reported ready' };
      // eslint-disable-next-line no-await-in-loop -- the driver's messages arrive one after the other
      const messages = await page.evaluate(() => window.__designMatchMessages);
      const next = messages.slice(seen);
      seen = messages.length;
      const done = next.find(message => message.state === 'ready' || message.state === 'error');
      for (const message of next) {
        if (message.state === 'resize') await page.setViewportSize({ width: maquette.width, height: Math.ceil(message.height) }); // eslint-disable-line no-await-in-loop
      }
      if (done) {
        if (done.state === 'error') return { error: `artifact frame in error: ${(done.errors || []).join(' | ')}` };
        const { x, y, w, h } = done.clip;
        return await finish(page, { x, y, w, h });
      }
      await page.waitForTimeout(100); // eslint-disable-line no-await-in-loop
    }
  } finally {
    await context.close();
  }
}

async function setScenario(url, scenario) {
  const response = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ scenario }) });
  if (!response.ok) throw new Error(`the simulated server refused scenario ${scenario} (${response.status})`);
}

/** Captures the front in the state of `frame`, as `entry` of the plan describes it. */
export async function captureFrontFrame(browser, { plan, contract, frame, entry }) {
  const { maquette } = contract;
  const screen = contract.screens.get(frame.id.split('/')[0]);
  const route = entry.route ?? screen.route;
  if (!route) return { error: `no route for screen ${screen.key}` };
  if (plan.scenarioUrl) await setScenario(plan.scenarioUrl, entry.scenario ?? 'default');
  const context = await newContext(browser, maquette, plan);
  if (plan.cookies.length) {
    const url = new URL(plan.baseUrl);
    await context.addCookies(plan.cookies.map(cookie => contextCookie(cookie, url.hostname)));
  }
  const page = await context.newPage();
  try {
    await page.clock.setFixedTime(new Date(maquette.clock));
    await page.addInitScript(({ runtime, css }) => {
      (0, eval)(runtime);
      const add = () => { const style = document.createElement('style'); style.id = 'design-match-freeze'; style.textContent = css; (document.head || document.documentElement).appendChild(style); };
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add, { once: true }); else add();
    }, { runtime: RUNTIME, css: freezeCss(plan.hide) });
    const content = entry.content ?? frame.content ?? screen.content ?? 'main';
    const hold = entry.hold ?? Boolean(frame.hold);
    await page.goto(`${plan.baseUrl}${route}`, { waitUntil: hold ? 'commit' : 'load', timeout: FRAME_TIMEOUT });
    if (hold) {
      // A loading screen is streamed while the server still reads: the document only ends with the data, or with the
      // error of a read given up. The screen is captured as soon as it shows, its styles and fonts applied; the page
      // is not parsed to its end, so the freeze is added here.
      await page.locator(content).first().waitFor({ state: 'visible', timeout: FRAME_TIMEOUT });
      await page.addStyleTag({ content: freezeCss(plan.hide) });
      await page.evaluate(() => document.fonts.ready.then(() => undefined));
    }
    const errors = await page.evaluate(options => window.__designMatch.play(options), { busy: plan.busy, hold, steps: entry.steps ?? [], settle: maquette.settle, keepFocus: Boolean(entry.keepFocus) });
    if (screen.grow && !frame.viewport) {
      for (let pass = 0; pass < 3; pass += 1) {
        const extra = await page.evaluate(selector => window.__designMatch.overflow(selector), content); // eslint-disable-line no-await-in-loop
        if (extra <= 0) break;
        const { height } = page.viewportSize();
        await page.setViewportSize({ width: maquette.width, height: height + extra }); // eslint-disable-line no-await-in-loop
        await page.evaluate(() => window.__designMatch.quiet(200, 1000)); // eslint-disable-line no-await-in-loop
      }
    }
    const region = await page.evaluate(({ selector, shell }) => window.__designMatch.clip(selector, shell), { selector: content, shell: Boolean(frame.shell) });
    if (!region) return { error: `content element not found: ${content}` };
    const result = await finish(page, region);
    return errors.length ? { ...result, warnings: errors } : result;
  } finally {
    await context.close();
  }
}
