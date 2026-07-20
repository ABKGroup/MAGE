#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Author-side helper: regenerate the committed .gz payloads from the
# currently-present raw files. Run this after you update an Ariane CSV, the
# netlist, or the floorplan DEF locally; then `git add *.gz` and commit.
#
# Usage:
#   bash designs/ariane/scripts/pack_data.sh
# ---------------------------------------------------------------------------
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARIANE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

pack_one() {
    local src="$1"
    [[ -f "$src" ]] || return 0
    echo "  pack:    $(basename "$src") -> $(basename "$src").gz"
    gzip -9 -c "$src" > "$src.gz"
}

echo "Packing Ariane raw files under $ARIANE_DIR"
for f in "$ARIANE_DIR"/data/ariane_*.csv \
         "$ARIANE_DIR"/synth_handoff/ariane.v \
         "$ARIANE_DIR"/synth_handoff/ariane.CON.sdc \
         "$ARIANE_DIR"/synth_handoff/ariane.def \
         "$ARIANE_DIR"/floorplan/ariane133_fp.def; do
    pack_one "$f"
done
echo "Done."
