#!/usr/bin/env bash
# CI self-test of the templates repository (MAIR-1273): copies a checkout and breaks every
# template of it in one way, so that the check job must refuse the result.
#
#   sabotage.sh <source dir> <output dir> <compile|example>
#
#   compile  each template.typ gets an unclosed expression: it no longer compiles;
#   example  each example.json becomes a JSON array: no object schema accepts it.
set -euo pipefail

src="${1:?source}"
out="${2:?output}"
kind="${3:?compile or example}"

rm -rf "$out" && mkdir -p "$out"
for dir in templates fonts assets; do
  [ -d "$src/$dir" ] && cp -R "$src/$dir" "$out/$dir"
done
count=0
for template in "$out"/templates/*/; do
  [ -f "$template/template.typ" ] || continue
  case "$kind" in
    compile) printf '\n#let broken = (\n' >> "$template/template.typ" ;;
    example) printf '["not", "the", "data", "of", "the", "schema"]\n' > "$template/example.json" ;;
    *) echo "unknown sabotage '$kind'" >&2; exit 2 ;;
  esac
  count=$((count + 1))
done
[ "$count" -gt 0 ] || { echo "no template to break in $src" >&2; exit 1; }
echo "broke $count template(s) ($kind)"
