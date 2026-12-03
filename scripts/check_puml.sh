#!/usr/bin/env bash
# Validate every PlantUML source file with PlantUML's -checkonly mode.
#
# Requires java on PATH and PLANTUML_JAR pointing at a PlantUML jar, e.g.:
#   PLANTUML_JAR=/path/to/plantuml.jar bash scripts/check_puml.sh
#
# Exits 0 only when every .puml file parses and renders syntactically.
set -euo pipefail

if [[ -z "${PLANTUML_JAR:-}" ]]; then
  echo "PLANTUML_JAR is required" >&2
  exit 2
fi
if [[ ! -f "$PLANTUML_JAR" ]]; then
  echo "PLANTUML_JAR does not exist: $PLANTUML_JAR" >&2
  exit 2
fi
if ! command -v java >/dev/null 2>&1; then
  echo "java was not found on PATH" >&2
  exit 2
fi

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

mapfile -t files < <(find . -name '*.puml' -not -path './.git/*' | sort)
if [[ "${#files[@]}" -eq 0 ]]; then
  echo "No .puml files found under $repo_root" >&2
  exit 2
fi

pass=0
fail=0
for file in "${files[@]}"; do
  if java -Djava.awt.headless=true -jar "$PLANTUML_JAR" -checkonly "$file" >/dev/null 2>&1; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "FAIL $file" >&2
  fi
done

echo "PASS=$pass FAIL=$fail"
[[ "$fail" -eq 0 ]]
