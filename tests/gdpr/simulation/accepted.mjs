// Accepted risks of the GDPR simulation (MAIR-497): the human decisions, versioned in the consumer
// repo (`gdpr-accepted-risks.yaml`). A high-risk AI finding whose fingerprint is listed no longer
// blocks; the deterministic checks cannot be accepted (fix the leak instead).
// A risk names either the `fingerprint` of one finding or, for the database findings only, a
// `scope: { table, column }` (MAIR-1468): the fingerprint of a database finding holds the whole
// value, so every schema or data change reopened the same accepted risk. A scope accepts every
// future finding of its column.
import { parse } from "yaml";

const IDENTIFIER = /^[a-z_][a-z0-9_]*$/;
const isMapping = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

const empty = () => ({ accepted: new Map(), scopes: new Map() });

/** @returns `accepted` (fingerprint → decision) and `scopes` (`table.column` → decision), both empty on an error. */
export function parseAccepted(text) {
  if (text === null || text === undefined) return { errors: [], ...empty() };
  let doc;
  try {
    doc = parse(text);
  } catch (error) {
    return { errors: [`not valid YAML: ${error.message}`], ...empty() };
  }
  if (!isMapping(doc) || doc.version !== 1 || !Array.isArray(doc.risks ?? [])) {
    return { errors: ["the file must be a mapping with `version: 1` and a `risks` list"], ...empty() };
  }
  const errors = [];
  const { accepted, scopes } = empty();
  (doc.risks ?? []).forEach((risk, i) => {
    const label = `risks[${i}]`;
    if (!isMapping(risk)) return errors.push(`${label}: must be { fingerprint or scope, reason, date, author }`);
    const byScope = risk.scope !== undefined;
    let scope = null;
    if (byScope && risk.fingerprint !== undefined) errors.push(`${label}: give either a fingerprint or a scope, not both`);
    else if (byScope) {
      const valid = isMapping(risk.scope) && Object.keys(risk.scope).every((key) => key === "table" || key === "column")
        && [risk.scope.table, risk.scope.column].every((name) => typeof name === "string" && IDENTIFIER.test(name));
      if (valid) scope = `${risk.scope.table}.${risk.scope.column}`;
      else errors.push(`${label}: scope must be { table, column }, two database names (no wildcard)`);
    } else if (typeof risk.fingerprint !== "string" || !/^[0-9a-f]{24}$/.test(risk.fingerprint)) errors.push(`${label}: fingerprint must be the 24 hex characters of the report`);
    if (typeof risk.reason !== "string" || !risk.reason.trim()) errors.push(`${label}: reason is required`);
    const date = risk.date instanceof Date ? risk.date.toISOString().slice(0, 10) : risk.date;
    if (typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date)) errors.push(`${label}: date must be YYYY-MM-DD`);
    if (typeof risk.author !== "string" || !risk.author.trim()) errors.push(`${label}: author is required`);
    const decision = { reason: risk.reason, date, author: risk.author };
    if (byScope) {
      if (scope === null) return;
      if (scopes.has(scope)) errors.push(`${label}: scope ${scope} is listed twice`);
      scopes.set(scope, decision);
    } else {
      if (accepted.has(risk.fingerprint)) errors.push(`${label}: fingerprint ${risk.fingerprint} is listed twice`);
      accepted.set(risk.fingerprint, decision);
    }
  });
  return { errors, ...(errors.length > 0 ? empty() : { accepted, scopes }) };
}

/** The decision that accepts a finding, with the `rule` that matched, or `null`. */
export function acceptanceOf(finding, { accepted = new Map(), scopes = new Map() }) {
  const byFingerprint = accepted.get(finding.fingerprint);
  if (byFingerprint) return { ...byFingerprint, rule: "fingerprint" };
  const byScope = finding.kind === "database" ? scopes.get(finding.where) : undefined;
  return byScope ? { ...byScope, rule: `scope ${finding.where}` } : null;
}
