import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, cpSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { main } from '../run.mjs';
import { startFront } from './fixtures/front/server.mjs';

// End to end in Chromium: DESIGN_MATCH_E2E=1 (lint.yml runs it inside the pinned Playwright image).
const enabled = process.env.DESIGN_MATCH_E2E === '1';

async function runTwice(frontUrl) {
  const work = mkdtempSync(join(tmpdir(), 'design-match-'));
  cpSync(fileURLToPath(new URL('./fixtures/artifact', import.meta.url)), join(work, 'artifact'), { recursive: true });
  writeFileSync(join(work, 'design-match.json'), JSON.stringify({
    artifact: 'artifact', baseUrl: frontUrl, scenarioUrl: `${frontUrl}/__design-match/scenario`,
    cookiesUrl: `${frontUrl}/__design-match/cookies`,
    frames: { 'accueil/liste/chargé/clair': {}, 'accueil/liste/erreur/clair': { scenario: 'error' }, 'accueil/liste/chargement/clair': { scenario: 'loading', hold: true }, 'accueil/liste/cassée/clair': {} },
  }));
  const results = [];
  for (const run of ['one', 'two']) {
    const out = join(work, run);
    // eslint-disable-next-line no-await-in-loop -- two runs in a row, to compare them
    const code = await main(['--plan', join(work, 'design-match.json'), '--out', out, '--mode', 'blocking', '--max-pixel-ratio', '0.5', '--max-text-mismatches', '0']);
    results.push({ code, json: JSON.parse(readFileSync(join(out, 'results.json'), 'utf8')) });
  }
  return results;
}

test('captures, compares and measures the frames of an artifact against a front', { skip: !enabled && 'DESIGN_MATCH_E2E=1 runs it' }, async () => {
  const front = await startFront();
  try {
    const [first, second] = await runTwice(front.url);
    const byId = Object.fromEntries(first.json.frames.map(frame => [frame.id, frame]));
    const loaded = byId['accueil/liste/chargé/clair'];
    assert.deepEqual(loaded.texts.mismatches.map(m => [m.text, m.differences['font-size']]), [['En cours', { artifact: '14px', front: '13px' }], ['À faire', { artifact: '14px', front: '13px' }]]);
    assert.ok(loaded.pixels.ratio > 0 && loaded.pixels.ratio < 0.05, `ratio ${loaded.pixels.ratio}`);
    // MAIR-1479: every variable was read as the page's text colour, so a real difference was lost or invented.
    const { variables } = first.json.frames.find(frame => frame.variables);
    // The equal ones are declared by both pages: none is missing on the front.
    assert.deepEqual(variables.onlyArtifact, []);
    assert.deepEqual(variables.differ, [{ name: '--mairie-border', artifact: 'rgb(216, 220, 226)', front: 'rgb(215, 224, 222)' }]);
    const error = byId['accueil/liste/erreur/clair'];
    assert.equal(error.texts.mismatches.length, 0);
    assert.equal(error.pixels.ratio, 0);
    // MAIR-1479: the loading screen is shot while the document is still streamed, not the error that ends it.
    const loading = byId['accueil/liste/chargement/clair'];
    assert.deepEqual([loading.texts.common, loading.texts.onlyArtifact, loading.texts.onlyFront], [1, [], []]);
    assert.equal(loading.pixels.ratio, 0);
    assert.match(byId['accueil/liste/cassée/clair'].artifactError, /not found: #absent/);
    // Blocking mode: the loaded frame has texts in gap and one artifact frame is in error.
    assert.equal(first.code, 1);
    // Two runs on the same inputs give the same result.
    assert.deepEqual(second.json.frames, first.json.frames);
  } finally {
    await front.close();
  }
});
