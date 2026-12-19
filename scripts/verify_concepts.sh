#!/usr/bin/env bash
# Step through every OKF concept: show it, then let YOU decide whether to verify it as human:Boss.
# Run it yourself in a terminal:   bash scripts/verify_concepts.sh
# `tokensaver okf verify` still asks you to type each concept id, so nothing is verified without you.
set -u
cd "$(dirname "$0")/.."
REVIEWER="Boss"
# Concepts with a weak claim (see okf_review_report.md). Fix these first, then remove them from this list.
FIX_FIRST=""

ids=$(cd knowledge && ls policies/*.md procedures/*.md | grep -v '/index.md$' | sed 's/\.md$//')
for id in $ids; do
  if grep -q "\"$id\"" knowledge/verified.lock 2>/dev/null; then echo "DONE  $id (already verified)"; continue; fi
  if [[ " $FIX_FIRST " == *" $id "* ]]; then
    echo "SKIP  $id  (fix the weak claim first, see okf_review_report.md)"
    continue
  fi
  clear
  echo "=== $id ==="
  sed -n '/^---$/,/^---$/!p' "knowledge/$id.md"
  echo
  read -r -p "Verify $id as human:$REVIEWER? [y = verify, s = skip, q = quit] " answer </dev/tty
  case "$answer" in
    y) uv run tokensaver okf verify "$id" --by "$REVIEWER" </dev/tty ;;
    q) break ;;
    *) echo "skipped $id" ;;
  esac
done
echo "Done. Check with: git diff --stat knowledge/"
