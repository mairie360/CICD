/**
 * MAIR-1390: the contract of an artifact's mockup frames (maquette/frames.js) and of the caller's plan.
 *
 * Artifact: `maquette/frames.js` sets `window.M360_MAQUETTE` = { schema, version, width, height, clock,
 * settle, busy, hide, screens: [{ key, file, route, content, grow }], frames: [{ id, title, shell,
 * viewport, hold, content, steps }] }; `maquette/driver.js`, loaded by each page, replays a frame when
 * `window.name` is `m360-frame:<id>` and posts `resize` then `ready` / `error` (README.md of this action).
 *
 * Plan (in the front's repository): how to put the front in the state of each frame (design-match.json).
 */
import vm from 'node:vm';

/** Schemas of `M360_MAQUETTE` this engine knows. An artifact without `schema` is read as schema 1. */
export const SCHEMAS = [1];
export const PLAN_SCHEMAS = [1];
const FRAME_ID = /^[^/\s]+\/[^/\s]+\/[^/\s]+\/[^/\s]+$/;

export class ContractError extends Error {}

const fail = message => { throw new ContractError(message); };
const isText = value => typeof value === 'string' && value.trim() !== '';

/** Evaluates maquette/frames.js in a sandbox and checks what the engine relies on. */
export function readMaquette(source, filename = 'maquette/frames.js') {
  const window = {};
  try {
    vm.runInNewContext(source, { window }, { filename, timeout: 1000 });
  } catch (error) {
    fail(`${filename} does not run: ${error.message}`);
  }
  if (!window.M360_MAQUETTE || typeof window.M360_MAQUETTE !== 'object') fail(`${filename} does not define window.M360_MAQUETTE`);
  // Plain data out of the sandbox (its objects belong to another realm).
  const maquette = JSON.parse(JSON.stringify(window.M360_MAQUETTE));
  const warnings = [];
  let schema = maquette.schema;
  if (schema === undefined) { schema = 1; warnings.push('no `schema` in M360_MAQUETTE: read as schema 1'); }
  if (!SCHEMAS.includes(schema)) fail(`unknown M360_MAQUETTE schema ${JSON.stringify(schema)} (known: ${SCHEMAS.join(', ')})`);
  const version = isText(maquette.version) || typeof maquette.version === 'number' ? String(maquette.version) : null;
  if (!version) warnings.push('no `version` in M360_MAQUETTE: the summary cannot say which version was compared');
  for (const key of ['width', 'height']) if (!Number.isInteger(maquette[key]) || maquette[key] <= 0) fail(`M360_MAQUETTE.${key} must be a positive integer`);
  if (!isText(maquette.clock) || Number.isNaN(new Date(maquette.clock).getTime())) fail('M360_MAQUETTE.clock must be a date (frozen clock of the frames)');
  if (!Array.isArray(maquette.screens) || !maquette.screens.length) fail('M360_MAQUETTE.screens must list the screens');
  if (!Array.isArray(maquette.frames) || !maquette.frames.length) fail('M360_MAQUETTE.frames must list the frames');
  const screens = new Map();
  for (const screen of maquette.screens) {
    if (!isText(screen.key) || !isText(screen.file)) fail('every screen needs a `key` and a `file`');
    if (screens.has(screen.key)) fail(`screen ${screen.key} is declared twice`);
    if (!isText(screen.route)) warnings.push(`screen ${screen.key} has no \`route\`: the plan must give one`);
    screens.set(screen.key, screen);
  }
  const ids = new Set();
  for (const frame of maquette.frames) {
    if (!isText(frame.id) || !FRAME_ID.test(frame.id)) fail(`frame id ${JSON.stringify(frame.id)} is not <screen>/<view>/<state>/<theme>`);
    if (ids.has(frame.id)) fail(`frame ${frame.id} is declared twice`);
    ids.add(frame.id);
    if (!screens.has(frame.id.split('/')[0])) fail(`frame ${frame.id} names no declared screen`);
    if (frame.steps !== undefined && !Array.isArray(frame.steps)) fail(`frame ${frame.id}: steps must be a list`);
  }
  return { maquette, schema, version, warnings, screens };
}

/** The screen of a frame. */
export const screenOf = (contract, frame) => contract.screens.get(frame.id.split('/')[0]);

/** Replaces `${NAME}` by the environment variable NAME (cookies of the plan, never written in the file). */
export const expandEnv = (value, env = process.env) => (typeof value === 'string'
  ? value.replace(/\$\{([A-Z0-9_]+)\}/g, (_, name) => { if (env[name] === undefined) fail(`plan: environment variable ${name} is not set`); return env[name]; })
  : value);

/** A cookie name the browser only keeps with the `Secure` attribute (RFC 6265bis cookie prefixes). */
const SECURE_PREFIX = /^__(Host|Secure)-/;

/**
 * The cookie handed to the browser context for the front at `hostname`. `secure` is kept, and forced for a
 * `__Host-` / `__Secure-` name: Chromium refuses those without it, even on `http://127.0.0.1`, where it still
 * sends a Secure cookie (a production front names its session cookie `__Host-accessToken`).
 */
export const contextCookie = (cookie, hostname) => ({
  name: cookie.name,
  value: cookie.value,
  domain: hostname,
  path: cookie.path ?? '/',
  secure: cookie.secure === true || SECURE_PREFIX.test(cookie.name),
});

/**
 * Reads the plan: { schema, artifact, baseUrl, scenarioUrl?, cookies?, cookiesUrl?, timezone?, busy?, frames: {
 * "<id>": { route?, scenario?, steps?, content?, skip? } } }. A frame of the artifact absent from the plan is
 * reported as not mapped; `skip` says why the front cannot reach it (reported, never compared).
 */
export function readPlan(json, env = process.env) {
  let plan;
  try { plan = typeof json === 'string' ? JSON.parse(json) : json; } catch (error) { fail(`plan is not JSON: ${error.message}`); }
  const schema = plan.schema ?? 1;
  if (!PLAN_SCHEMAS.includes(schema)) fail(`unknown plan schema ${JSON.stringify(schema)}`);
  if (!isText(plan.artifact)) fail('plan.artifact must name the folder of the artifact copy');
  if (!isText(plan.baseUrl)) fail('plan.baseUrl must give the URL of the front under test');
  if (!plan.frames || typeof plan.frames !== 'object') fail('plan.frames must map frame ids to states');
  if (plan.cookiesUrl !== undefined && !isText(plan.cookiesUrl)) fail('plan.cookiesUrl must be the URL of the session cookies');
  if (plan.inject !== undefined && typeof plan.inject !== 'boolean') fail('plan.inject must be true or false');
  if ((plan.cookies ?? []).some(cookie => cookie?.secure !== undefined && typeof cookie.secure !== 'boolean')) fail('plan.cookies[].secure must be true or false');
  for (const [id, entry] of Object.entries(plan.frames)) {
    if (!FRAME_ID.test(id)) fail(`plan: ${id} is not a frame id`);
    if (entry.skip !== undefined && !isText(entry.skip)) fail(`plan: ${id}.skip must say why`);
    if (entry.steps !== undefined && !Array.isArray(entry.steps)) fail(`plan: ${id}.steps must be a list`);
  }
  return {
    schema,
    artifact: plan.artifact,
    baseUrl: plan.baseUrl.replace(/\/$/, ''),
    scenarioUrl: plan.scenarioUrl ? expandEnv(plan.scenarioUrl, env) : null,
    cookies: (plan.cookies ?? []).map(cookie => ({ ...cookie, value: expandEnv(cookie.value, env) })),
    cookiesUrl: plan.cookiesUrl ? expandEnv(plan.cookiesUrl, env) : null,
    inject: plan.inject === true,
    timezone: plan.timezone ?? 'Europe/Paris',
    locale: plan.locale ?? 'fr-FR',
    busy: plan.busy ?? '[aria-busy="true"], .mairie-skeleton',
    hide: plan.hide ?? [],
    frames: plan.frames,
  };
}
