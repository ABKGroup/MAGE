#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Ariane macro-placement evaluation orchestrator.
#
# Takes a candidate macro_placement.tcl (the output of the LLM pipeline) and
# a scratch run directory; stages the Innovus eval flow under $RUN_DIR/eval_run
# and launches innovus.
#
# Usage:
#   bash designs/ariane/scripts/run_eval.sh <macro_placement.tcl> <run_dir>
#
# Environment:
#   VLM_MP_ROOT  (auto-detected from script location if unset)
# ---------------------------------------------------------------------------
set -euo pipefail

if [[ $# -lt 2 ]]; then
    echo "Usage: $0 <macro_placement.tcl> <run_dir>" >&2
    exit 1
fi

MACRO_PLACE_TCL="$1"
RUN_DIR="$2"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARIANE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$ARIANE_DIR/../.." && pwd)"
export VLM_MP_ROOT="${VLM_MP_ROOT:-$REPO_ROOT}"

# Sanity checks
if [[ ! -f "$MACRO_PLACE_TCL" ]]; then
    echo "Error: MACRO_PLACE_TCL '$MACRO_PLACE_TCL' does not exist." >&2
    exit 1
fi
if [[ ! -d "$RUN_DIR" ]]; then
    mkdir -p "$RUN_DIR"
fi

MACRO_PLACE_TCL="$(realpath "$MACRO_PLACE_TCL")"
RUN_DIR="$(realpath "$RUN_DIR")"

# Stage the flow directory as eval_run/ under RUN_DIR.
EVAL_RUN="$RUN_DIR/eval_run"
if [[ -d "$EVAL_RUN" ]]; then
    echo "Warning: $EVAL_RUN already exists; removing and re-staging."
    rm -rf "$EVAL_RUN"
fi
cp -r "$ARIANE_DIR/flow" "$EVAL_RUN"

# Ensure extracted raw files are present.
bash "$ARIANE_DIR/scripts/extract_data.sh"

# Link the candidate placement TCL so run_invs.tcl's `source macro_placement.tcl`
# resolves in the current working directory.
cd "$EVAL_RUN"
ln -sf "$MACRO_PLACE_TCL" macro_placement.tcl

echo "Launching Innovus in $EVAL_RUN"
echo "  VLM_MP_ROOT      = $VLM_MP_ROOT"
echo "  macro_placement  = $MACRO_PLACE_TCL"
exec ./run.sh
