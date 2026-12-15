/**
 * MAIR-1390: pixel and text comparison of a frame captured on both sides.
 * - Pixels: both images are laid on a white canvas of the larger size (no scaling: a frame of another size is
 *   a difference), then pixelmatch counts the pixels that differ (anti-aliasing ignored).
 * - Texts: a text found on both sides is compared on its computed style (family, size, weight, line height,
 *   colour, letter spacing); a text found on one side only is listed.
 */
import pixelmatch from 'pixelmatch';
import { PNG } from 'pngjs';

export const STYLE_PROPS = ['font-family', 'font-size', 'font-weight', 'line-height', 'color', 'letter-spacing'];

function onCanvas(png, width, height) {
  const canvas = new PNG({ width, height });
  canvas.data.fill(255);
  PNG.bitblt(png, canvas, 0, 0, png.width, png.height, 0, 0);
  return canvas;
}

/** { ratio, pixels, size: { artifact, front }, diff, sideBySide } for two PNG buffers. */
export function comparePixels(artifactPng, frontPng, { threshold = 0.1 } = {}) {
  const artifact = PNG.sync.read(artifactPng);
  const front = PNG.sync.read(frontPng);
  const width = Math.max(artifact.width, front.width);
  const height = Math.max(artifact.height, front.height);
  const a = onCanvas(artifact, width, height);
  const f = onCanvas(front, width, height);
  const diff = new PNG({ width, height });
  const pixels = pixelmatch(a.data, f.data, diff.data, width, height, { threshold, includeAA: false });
  const gap = 16;
  const side = new PNG({ width: width * 3 + gap * 2, height });
  side.data.fill(255);
  PNG.bitblt(a, side, 0, 0, width, height, 0, 0);
  PNG.bitblt(f, side, 0, 0, width, height, width + gap, 0);
  PNG.bitblt(diff, side, 0, 0, width, height, (width + gap) * 2, 0);
  return {
    pixels,
    ratio: pixels / (width * height),
    size: { artifact: { w: artifact.width, h: artifact.height }, front: { w: front.width, h: front.height } },
    diff: PNG.sync.write(diff),
    sideBySide: PNG.sync.write(side),
  };
}

const key = text => text.replace(/\s+/g, ' ').trim().toLowerCase();

/** Groups texts by their normalized content, keeping the order of appearance. */
function byText(texts) {
  const groups = new Map();
  for (const item of texts) {
    const k = key(item.text);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(item);
  }
  return groups;
}

/** Texts compared one to one (n-th occurrence with n-th occurrence). */
export function compareTexts(artifactTexts, frontTexts) {
  const artifact = byText(artifactTexts);
  const front = byText(frontTexts);
  const mismatches = [];
  const onlyArtifact = [];
  const onlyFront = [];
  let common = 0;
  for (const [k, items] of artifact) {
    const others = front.get(k) ?? [];
    items.forEach((item, index) => {
      const other = others[index];
      if (!other) { onlyArtifact.push(item.text); return; }
      common += 1;
      const differences = {};
      for (const prop of STYLE_PROPS) if (item.style[prop] !== other.style[prop]) differences[prop] = { artifact: item.style[prop], front: other.style[prop] };
      if (Object.keys(differences).length) mismatches.push({ text: item.text, component: other.component ?? null, differences });
    });
  }
  for (const [k, items] of front) {
    const count = artifact.get(k)?.length ?? 0;
    items.slice(count).forEach(item => onlyFront.push(item.text));
  }
  const byComponent = {};
  for (const mismatch of mismatches) {
    const name = mismatch.component ?? '(hors lib)';
    byComponent[name] = (byComponent[name] ?? 0) + 1;
  }
  return { common, mismatches, onlyArtifact, onlyFront, byComponent };
}

/** --mairie-* variables declared on both sides with another value, or on one side only. */
// Both captures stop the motion, each its own way (the artifact's driver, the front's reduced motion): the
// duration tokens differ by construction.
const MOTION_VARIABLES = /^--mairie-(motion-|ease-|tooltip-delay)/;

export function compareVariables(artifact = {}, front = {}) {
  const differ = [];
  for (const name of Object.keys(artifact)) {
    if (MOTION_VARIABLES.test(name)) continue;
    if (name in front && artifact[name].replace(/\s+/g, '').toLowerCase() !== front[name].replace(/\s+/g, '').toLowerCase()) differ.push({ name, artifact: artifact[name], front: front[name] });
  }
  const onlyArtifact = Object.keys(artifact).filter(name => !(name in front));
  return { differ, onlyArtifact };
}
