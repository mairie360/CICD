import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { ContractError, expandEnv, readMaquette, readPlan } from '../contract.mjs';

const fixture = readFileSync(new URL('./fixtures/artifact/maquette/frames.js', import.meta.url), 'utf8');
const minimal = extra => `window.M360_MAQUETTE = Object.assign({ width: 1440, height: 900, clock: '2026-12-07T10:00:00',
  screens: [{ key: 'projets', file: 'projets.html', route: '/projets' }], frames: [{ id: 'projets/liste/chargé/clair', steps: [] }] }, ${JSON.stringify(extra)});`;

test('reads the frames of an artifact, with its version and schema', () => {
  const contract = readMaquette(fixture);
  assert.equal(contract.schema, 1);
  assert.equal(contract.version, '2026-12-14');
  assert.deepEqual(contract.maquette.frames.map(frame => frame.id), ['accueil/liste/chargé/clair', 'accueil/liste/erreur/clair', 'accueil/liste/cassée/clair']);
  assert.deepEqual(contract.warnings, []);
});

test('reads an artifact without schema nor version as schema 1, with warnings', () => {
  const contract = readMaquette(minimal({}));
  assert.equal(contract.schema, 1);
  assert.equal(contract.version, null);
  assert.equal(contract.warnings.length, 2);
});

test('refuses a schema it does not know', () => {
  assert.throws(() => readMaquette(minimal({ schema: 2 })), ContractError);
});

test('refuses frames that break the contract', () => {
  assert.throws(() => readMaquette(minimal({ frames: [{ id: 'projets/liste' }] })), /not <screen>/);
  assert.throws(() => readMaquette(minimal({ frames: [{ id: 'autre/liste/chargé/clair' }] })), /names no declared screen/);
  assert.throws(() => readMaquette(minimal({ frames: [{ id: 'projets/a/b/c' }, { id: 'projets/a/b/c' }] })), /declared twice/);
  assert.throws(() => readMaquette(minimal({ clock: 'demain' })), /clock/);
  assert.throws(() => readMaquette('window.X = 1;'), /does not define/);
  assert.throws(() => readMaquette('throw new Error("boom")'), /does not run/);
});

test('reads a plan and expands the environment in its cookies', () => {
  const plan = readPlan(JSON.stringify({
    artifact: 'design/maquette', baseUrl: 'http://127.0.0.1:5000/', scenarioUrl: 'http://127.0.0.1:4010/__design-match/scenario',
    cookies: [{ name: 'accessToken', value: '${TOKEN}' }],
    cookiesUrl: 'http://127.0.0.1:${MOCK_PORT}/__design-match/cookies',
    frames: { 'projets/liste/chargé/clair': {}, 'projets/liste/vide/clair': { skip: 'Pas servi par le BFF' } },
  }), { TOKEN: 'jwt', MOCK_PORT: '4010' });
  assert.equal(plan.baseUrl, 'http://127.0.0.1:5000');
  assert.deepEqual(plan.cookies, [{ name: 'accessToken', value: 'jwt' }]);
  assert.equal(plan.cookiesUrl, 'http://127.0.0.1:4010/__design-match/cookies');
  assert.equal(plan.timezone, 'Europe/Paris');
});

test('refuses an invalid plan', () => {
  assert.throws(() => readPlan('{'), /not JSON/);
  assert.throws(() => readPlan({ baseUrl: 'x', frames: {} }), /artifact/);
  assert.throws(() => readPlan({ artifact: 'a', baseUrl: 'x', frames: { nope: {} } }), /not a frame id/);
  assert.throws(() => readPlan({ artifact: 'a', baseUrl: 'x', frames: { 'a/b/c/d': { skip: '' } } }), /say why/);
  assert.throws(() => readPlan({ artifact: 'a', baseUrl: 'x', cookiesUrl: 3, frames: {} }), /cookiesUrl/);
  assert.throws(() => expandEnv('${MISSING_VAR_X}', {}), /MISSING_VAR_X/);
});
