#!/usr/bin/env bash
# Builds the final submission ZIP, excluding dev artifacts, secrets, and
# anything git-ignored. Run from the project root.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

OUTPUT="${1:-contract-processor-submission.zip}"
rm -f "$OUTPUT"

git ls-files -z --cached --others --exclude-standard \
  | xargs -0 zip -q "$OUTPUT"

echo "Wrote $OUTPUT ($(du -h "$OUTPUT" | cut -f1))"
echo "File count: $(unzip -l "$OUTPUT" | tail -1 | awk '{print $2}')"
