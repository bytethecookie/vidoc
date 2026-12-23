#!/usr/bin/env bash
# Run the test suite for one product: core + that product's tests.
#   bash tools/run_tests.sh clips     (inside the vidoc image, or from a checkout)
#   bash tools/run_tests.sh docs
#   bash tools/run_tests.sh agent     (vidoc-mcp stands alone: only its own tests)
#   bash tools/run_tests.sh           (everything, from a checkout)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$ROOT/core:$ROOT/clips:$ROOT/docs:$ROOT/agent"
cd "$ROOT"

product="${1:-all}"
if [ "$product" = "all" ]; then
  dirs="core"
  [ -d "$ROOT/clips" ] && dirs="$dirs clips"
  [ -d "$ROOT/docs" ] && dirs="$dirs docs"
  [ -d "$ROOT/agent" ] && dirs="$dirs agent"
elif [ "$product" = "agent" ]; then
  dirs="agent"
else
  dirs="core $product"
fi

total=0
for dir in $dirs; do
  printf '=== %s/tests\n' "$dir"
  log="/tmp/vidoc-tests-${dir}.log"
  if ! python -m unittest discover -s "$dir/tests" -t "$ROOT" 2>&1 | tee "$log"; then
    printf 'FAILED: %s/tests\n' "$dir"
    exit 1
  fi
  count="$(grep -oE 'Ran [0-9]+ tests' "$log" | grep -oE '[0-9]+' | head -1)"
  total=$((total + ${count:-0}))
done
printf 'TOTAL: %s tests (%s)\n' "$total" "$dirs"
