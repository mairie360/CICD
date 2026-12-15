import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PNG } from 'pngjs';

import { comparePixels, compareTexts, compareVariables } from '../compare.mjs';
import { frameStatus, summary, verdict } from '../report.mjs';

const png = (width, height, colour) => {
  const image = new PNG({ width, height });
  for (let i = 0; i < image.data.length; i += 4) image.data.set(colour, i);
  return PNG.sync.write(image);
};
const style = (size, weight = '400') => ({ 'font-family': 'geist', 'font-size': size, 'font-weight': weight, 'line-height': '24px', color: 'rgb(56, 63, 81)', 'letter-spacing': 'normal' });

test('counts no difference between two identical images', () => {
  const result = comparePixels(png(10, 10, [10, 20, 30, 255]), png(10, 10, [10, 20, 30, 255]));
  assert.equal(result.pixels, 0);
  assert.equal(result.ratio, 0);
});

test('counts every pixel of another colour, and a size gap as a difference', () => {
  assert.equal(comparePixels(png(10, 10, [0, 0, 0, 255]), png(10, 10, [255, 0, 0, 255])).ratio, 1);
  const sized = comparePixels(png(10, 10, [0, 0, 0, 255]), png(10, 5, [0, 0, 0, 255]));
  assert.equal(sized.ratio, 0.5);
  assert.deepEqual(sized.size, { artifact: { w: 10, h: 10 }, front: { w: 10, h: 5 } });
  assert.equal(PNG.sync.read(sized.sideBySide).width, 10 * 3 + 32);
});

test('compares the style of common texts and lists the texts of one side', () => {
  const result = compareTexts(
    [{ text: 'Projets', style: style('26px', '650') }, { text: 'En cours', style: style('14px') }, { text: 'Dans 3 jours', style: style('14px') }],
    [{ text: 'Projets', style: style('26px', '650') }, { text: 'En  cours ', style: style('13px'), component: 'StatusPill' }, { text: 'Notifications', style: style('14px') }],
  );
  assert.equal(result.common, 2);
  assert.deepEqual(result.mismatches, [{ text: 'En cours', component: 'StatusPill', differences: { 'font-size': { artifact: '14px', front: '13px' } } }]);
  assert.deepEqual(result.onlyArtifact, ['Dans 3 jours']);
  assert.deepEqual(result.onlyFront, ['Notifications']);
  assert.deepEqual(result.byComponent, { StatusPill: 1 });
});

test('pairs repeated texts one to one', () => {
  const result = compareTexts([{ text: 'Voir', style: style('14px') }, { text: 'Voir', style: style('14px') }], [{ text: 'Voir', style: style('14px') }]);
  assert.equal(result.common, 1);
  assert.deepEqual(result.onlyArtifact, ['Voir']);
});

test('compares the --mairie-* variables', () => {
  assert.deepEqual(compareVariables({ '--mairie-shadow': '0 1px 2px rgb(0 0 0 / 6%)', '--mairie-text': '#383f51' }, { '--mairie-shadow': '0 1px 2px rgb(0 0 0 / 5%)', '--mairie-text': '#383F51' }),
    { differ: [{ name: '--mairie-shadow', artifact: '0 1px 2px rgb(0 0 0 / 6%)', front: '0 1px 2px rgb(0 0 0 / 5%)' }], onlyArtifact: [] });
  // Both captures stop the motion: its tokens are not compared.
  assert.deepEqual(compareVariables({ '--mairie-motion-base': '240ms', '--mairie-tooltip-delay': '0ms' }, { '--mairie-motion-base': '0ms', '--mairie-tooltip-delay': '0s' }).differ, []);
});

const compared = (ratio, mismatches) => ({ id: 'a/b/c/d', pixels: { ratio, size: { artifact: { w: 1, h: 1 }, front: { w: 1, h: 1 } } }, texts: { common: 3, mismatches: Array(mismatches).fill({}), onlyArtifact: [], onlyFront: [], byComponent: {} } });
const thresholds = { maxPixelRatio: 0.02, maxTextMismatches: 0 };

test('never fails in informative mode', () => {
  assert.equal(verdict([compared(0.5, 3), { id: 'x', artifactError: 'boom' }], { mode: 'informative', ...thresholds }).pass, true);
});

test('fails in blocking mode over a threshold or on a frame in error, never on a skipped frame', () => {
  assert.equal(verdict([compared(0.01, 0)], { mode: 'blocking', ...thresholds }).pass, true);
  assert.equal(verdict([compared(0.03, 0)], { mode: 'blocking', ...thresholds }).pass, false);
  assert.equal(verdict([compared(0.01, 1)], { mode: 'blocking', ...thresholds }).pass, false);
  assert.equal(verdict([{ id: 'x', artifactError: 'boom' }], { mode: 'blocking', ...thresholds }).pass, false);
  assert.equal(verdict([{ id: 'x', skipped: 'pas servi' }, { id: 'y', unmapped: true }], { mode: 'blocking', ...thresholds }).pass, true);
  assert.equal(frameStatus({ id: 'x', frontError: 'timeout' }, thresholds), 'front-error');
  // A step of the plan the front did not play: the comparison is not the frame's state.
  const unplayed = { ...compared(0, 0), frontWarnings: ['step 1: not found: main [role=tab] «Sécurité»'] };
  assert.equal(frameStatus(unplayed, thresholds), 'front-steps');
  assert.equal(verdict([unplayed], { mode: 'blocking', ...thresholds }).pass, false);
  assert.match(summary({ results: [unplayed], contract: { schema: 1, warnings: [] }, options: { mode: 'informative', ...thresholds }, verdict: { pass: true, failing: 1 } }), /étape du plan non jouée sur le front : step 1: not found/);
});

test('writes the version of the artifact and one line per frame in the summary', () => {
  const markdown = summary({
    results: [compared(0.0123, 1), { id: 'a/b/vide/d', skipped: 'Pas servi | par le BFF' }],
    contract: { version: '2026-12-14', schema: 1, warnings: [] },
    options: { mode: 'informative', ...thresholds },
    verdict: { pass: true, failing: 1 },
    artifactName: 'Front unique',
  });
  assert.match(markdown, /Version de l’artefact comparée : \*\*2026-12-14\*\*/);
  assert.match(markdown, /\| `a\/b\/c\/d` \| 1\.23 % \| 1 \/ 3 \| 0 \| 0 \| au-dessus du seuil \|/);
  assert.match(markdown, /non comparée \(plan\) : Pas servi \\\| par le BFF/);
  assert.match(markdown, /Mode informatif/);
});
