/**
 * MAIR-1390: verdict and job summary of a comparison.
 * - `informative`: never fails, whatever the gaps.
 * - `blocking`: fails when a compared frame is above a threshold (pixel ratio or texts in gap), when a frame
 *   of the artifact is in error (an artifact must replay without error before it is validated), or when a
 *   frame of the plan cannot be captured on the front.
 * Frames the plan skips (with their reason) and frames it does not map are listed, never compared.
 */

export const MODES = ['informative', 'blocking'];

const percent = ratio => `${(ratio * 100).toFixed(2)} %`;
const cell = text => String(text ?? '').replace(/\|/g, '\\|').replace(/\n/g, ' ');

/** Status of one frame result: compared, over, artifact-error, front-error, skipped, unmapped. */
export function frameStatus(result, thresholds) {
  if (result.skipped) return 'skipped';
  if (result.unmapped) return 'unmapped';
  if (result.artifactError) return 'artifact-error';
  if (result.frontError) return 'front-error';
  // A step of the plan the front did not play: the capture is not the state of the frame.
  if (result.frontWarnings?.length) return 'front-steps';
  const over = result.pixels.ratio > thresholds.maxPixelRatio || result.texts.mismatches.length > thresholds.maxTextMismatches;
  return over ? 'over' : 'compared';
}

export function verdict(results, { mode, maxPixelRatio, maxTextMismatches }) {
  const statuses = results.map(result => frameStatus(result, { maxPixelRatio, maxTextMismatches }));
  const failing = statuses.filter(status => ['over', 'artifact-error', 'front-error', 'front-steps'].includes(status)).length;
  return { failing, pass: mode !== 'blocking' || failing === 0 };
}

const LABEL = {
  compared: 'sous le seuil', over: 'au-dessus du seuil', 'artifact-error': 'frame de l’artefact en erreur',
  'front-error': 'front non capturé', 'front-steps': 'étape du plan non jouée sur le front', skipped: 'non comparée (plan)', unmapped: 'absente du plan',
};

/** Markdown of the job summary. */
export function summary({ results, contract, options, verdict: decision, artifactName }) {
  const lines = [];
  lines.push(`## Comparaison au rendu de l’artefact${artifactName ? ` « ${cell(artifactName)} »` : ''}`);
  lines.push('');
  lines.push(`Version de l’artefact comparée : **${cell(contract.version ?? 'non déclarée')}** (schéma ${contract.schema}). `
    + `Mode **${options.mode === 'blocking' ? 'bloquant' : 'informatif'}**, seuils : ${percent(options.maxPixelRatio)} de pixels, `
    + `${options.maxTextMismatches} texte(s) en écart par frame.`);
  for (const warning of contract.warnings) lines.push(`> ${cell(warning)}`);
  lines.push('');
  const counted = results.reduce((acc, result) => { const s = frameStatus(result, options); acc[s] = (acc[s] ?? 0) + 1; return acc; }, {});
  lines.push(Object.entries(counted).map(([status, n]) => `${n} ${LABEL[status]}`).join(' · '));
  lines.push('');
  lines.push('| Frame | Écart de pixels | Textes en écart | Seulement l’artefact | Seulement le front | Statut |');
  lines.push('| --- | ---: | ---: | ---: | ---: | --- |');
  for (const result of results) {
    const status = frameStatus(result, options);
    if (['skipped', 'unmapped', 'artifact-error', 'front-error', 'front-steps'].includes(status)) {
      const why = result.skipped ?? result.artifactError ?? result.frontError ?? result.frontWarnings?.join(' · ') ?? '';
      lines.push(`| \`${cell(result.id)}\` | – | – | – | – | ${LABEL[status]}${why ? ` : ${cell(why)}` : ''} |`);
      continue;
    }
    const size = result.pixels.size;
    const sized = size.artifact.w !== size.front.w || size.artifact.h !== size.front.h ? ` (${size.artifact.w}×${size.artifact.h} / ${size.front.w}×${size.front.h})` : '';
    lines.push(`| \`${cell(result.id)}\` | ${percent(result.pixels.ratio)}${sized} | ${result.texts.mismatches.length} / ${result.texts.common} | ${result.texts.onlyArtifact.length} | ${result.texts.onlyFront.length} | ${LABEL[status]} |`);
  }
  const components = {};
  for (const result of results) for (const [name, n] of Object.entries(result.texts?.byComponent ?? {})) components[name] = (components[name] ?? 0) + n;
  if (Object.keys(components).length) {
    lines.push('');
    lines.push('### Textes en écart par composant de la lib');
    lines.push('');
    lines.push('| Composant | Textes |');
    lines.push('| --- | ---: |');
    for (const [name, n] of Object.entries(components).sort((a, b) => b[1] - a[1])) lines.push(`| ${cell(name)} | ${n} |`);
  }
  const variables = results.find(result => result.variables)?.variables;
  if (variables?.differ.length) {
    lines.push('');
    lines.push(`### Variables \`--mairie-*\` d’écriture différente (${variables.differ.length})`);
    lines.push('');
    for (const v of variables.differ.slice(0, 30)) lines.push(`- \`${cell(v.name)}\` : artefact \`${cell(v.artifact)}\`, front \`${cell(v.front)}\``);
  }
  lines.push('');
  lines.push(decision.pass
    ? (options.mode === 'blocking' ? 'Toutes les frames comparées sont sous le seuil.' : 'Mode informatif : la vérification ne bloque pas.')
    : `${decision.failing} frame(s) au-dessus du seuil ou en erreur : la vérification échoue.`);
  lines.push('');
  lines.push('Images côte à côte (artefact | front | différence) et mesures détaillées : artefact de build `design-match`.');
  return `${lines.join('\n')}\n`;
}
