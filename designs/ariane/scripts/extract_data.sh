#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Decompress the committed .gz payloads into the raw .csv/.v/.def files the
# flow expects. Idempotent: only re-extracts when the .gz is newer than the
# existing output (or the output is missing).
#
# Usage:
#   bash designs/ariane/scripts/extract_data.sh
#   # or source it — both work:
#   source designs/ariane/scripts/extract_data.sh
#
# Sets VLM_MP_ROOT if not already set (resolved from this script's location).
# ---------------------------------------------------------------------------
set -euo pipefail

# Resolve this script's absolute path (works whether the script is sourced
# via 'source' or executed directly).
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
    THIS_SCRIPT="${BASH_SOURCE[0]}"
else
    THIS_SCRIPT="$0"
fi
SCRIPT_DIR="$(cd "$(dirname "$THIS_SCRIPT")" && pwd)"
ARIANE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$ARIANE_DIR/../.." && pwd)"
export VLM_MP_ROOT="${VLM_MP_ROOT:-$REPO_ROOT}"

extract_one() {
    local gz="$1"
    local out="${gz%.gz}"
    if [[ -f "$out" && "$out" -nt "$gz" ]]; then
        return 0  # up-to-date
    fi
    echo "  extract: $(basename "$gz") -> $(basename "$out")"
    gunzip -k -c "$gz" > "$out"
}

echo "Extracting Ariane data under $ARIANE_DIR"
for dir in data synth_handoff floorplan; do
    if [[ -d "$ARIANE_DIR/$dir" ]]; then
        shopt -s nullglob
        for gz in "$ARIANE_DIR/$dir"/*.gz; do
            extract_one "$gz"
        done
        shopt -u nullglob
    fi
done

# The CMP reference run (ref_cmp/) reads the same design CSVs from its own
# eval_run/llm_eval/. Rather than duplicating ~35 MB of CSVs, expose the
# already-extracted data/ files via symlinks. Safe to rerun (idempotent).
REF_CMP_LLM="$ARIANE_DIR/ref_cmp/eval_run/llm_eval"
if [[ -d "$REF_CMP_LLM" ]]; then
    shopt -s nullglob
    for csv in "$ARIANE_DIR/data"/ariane_*.csv; do
        target="$REF_CMP_LLM/$(basename "$csv")"
        # relative link: ref_cmp/eval_run/llm_eval -> ../../../data
        ln -sfn "../../../data/$(basename "$csv")" "$target"
    done
    shopt -u nullglob
fi

echo "Done. VLM_MP_ROOT=$VLM_MP_ROOT"
