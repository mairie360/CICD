// Mechanical pull requests (MAIR-1248, epic MAIR-1242): a version bump, a regenerated contract or a
// lockfile. They need no ticket, no issue and no reviewer, and are exempt from the GDPR checklist:
// they cannot add, expose or log personal data. The class is decided from the diff alone, so that a
// title or a label cannot claim it:
//
// - a lockfile (package-lock.json, Cargo.lock, ...) is always mechanical;
// - a contract file that a front rebuilds from its package (contracts/openapi.json, contracts/bff.d.ts)
//   is mechanical when the same PR bumps a `@<scope>/*-openapi` dependency; elsewhere (a BFF, whose
//   contracts/openapi.json is its hand-edited source) it is not;
// - a manifest (package.json, Cargo.toml, .cargo/config.toml, the workflows, compose files,
//   Dockerfiles, renovate.json, Deploiment's clusters/**/*.yaml) is mechanical when its diff only replaces versions: every removed line
//   has an added twin that differs only by version numbers, commit shas or image digests.
//
// Anything else (source, tests, docs, a new dependency, a new line) makes the PR functional.

const LOCKFILES = new Set(["package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock"]);
const CONTRACTS = new Set(["contracts/openapi.json", "contracts/bff.d.ts"]);
const MANIFEST = [
  /(^|\/)package\.json$/,
  /(^|\/)Cargo\.toml$/,
  /(^|\/)\.cargo\/config\.toml$/,
  /^\.github\/workflows\/[^/]+\.ya?ml$/,
  /(^|\/)docker-compose[^/]*\.ya?ml$/,
  /(^|\/)(?:[^/]+\.)?Dockerfile$/,
  /(^|\/)Dockerfile\.[^/]+$/,
  /(^|\/)renovate\.json5?$/,
  // Deploiment: the image tags of an environment (promote-all.yml of mairie360/CICD, MAIR-1243).
  /^clusters\/.+\.ya?ml$/,
];
const CONTRACT_BUMP = /^\+\s*"@[\w.-]+\/[\w.-]+-openapi"\s*:/;

// The line with every version, commit sha and digest replaced by a placeholder.
export function normalize(line) {
  return line
    .replace(/sha256:[0-9a-f]{64}/g, "<digest>")
    .replace(/\bv?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\b/g, "<version>")
    .replace(/\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b/g, "<sha>");
}

// { path: { removed: [lines], added: [lines] } } of a unified diff.
export function splitDiff(diff) {
  const files = {};
  let current = null;
  for (const line of String(diff ?? "").split(/\r?\n/)) {
    const header = /^diff --git a\/(.+?) b\/(.+)$/.exec(line);
    if (header) {
      current = files[header[2]] = { removed: [], added: [] };
      continue;
    }
    if (!current || line.startsWith("+++") || line.startsWith("---")) continue;
    if (line.startsWith("+")) current.added.push(line);
    else if (line.startsWith("-")) current.removed.push(line);
  }
  return files;
}

// True when the change only replaces versions: same lines once the versions are normalized.
export function versionsOnly({ removed, added }) {
  if (removed.length === 0 || removed.length !== added.length) return false;
  const count = (lines) => {
    const map = new Map();
    for (const line of lines) {
      const key = normalize(line.slice(1));
      map.set(key, (map.get(key) ?? 0) + 1);
    }
    return map;
  };
  const before = count(removed);
  const after = count(added);
  if (before.size !== after.size) return false;
  for (const [key, n] of before) if (after.get(key) !== n) return false;
  return true;
}

// { mechanical, kinds, reasons }: `reasons` lists the files that make the PR functional.
export function classify({ changedFiles, diff }) {
  const files = splitDiff(diff);
  const bumpsContract = Object.entries(files).some(
    ([path, change]) => /(^|\/)package\.json$/.test(path) && change.added.some((line) => CONTRACT_BUMP.test(line)),
  );
  const kinds = new Set();
  const reasons = [];
  if (changedFiles.length === 0) reasons.push("the PR changes no file");
  for (const path of changedFiles) {
    const name = path.split("/").pop();
    if (LOCKFILES.has(name)) {
      kinds.add("lockfile");
    } else if (CONTRACTS.has(path) && bumpsContract) {
      kinds.add("regenerated contract");
    } else if (MANIFEST.some((re) => re.test(path)) && files[path] && versionsOnly(files[path])) {
      kinds.add("version bump");
    } else {
      reasons.push(`${path} is not a lockfile, a regenerated contract or a version-only change`);
    }
  }
  return { mechanical: reasons.length === 0, kinds: [...kinds].sort(), reasons };
}
