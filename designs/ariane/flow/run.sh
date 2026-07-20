#!/bin/bash
# This script was written and developed by ABKGroup students at UCSD. However, the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

# ---------------------------------------------------------------------------
# Ariane macro-placement evaluation flow (Innovus).
#
# Invoked from: designs/ariane/scripts/run_eval.sh (which sets VLM_MP_ROOT
# and stages macro_placement.tcl into the per-run eval_run/ directory).
# ---------------------------------------------------------------------------

# Load the EDA tools. Tested on Innovus 21.1.
# If your site does not use environment modules, comment these out and
# ensure `innovus` is on PATH before invoking this script.
# Source the modules init script so `module` is available in subshells even
# when not interactive; harmless if already sourced.
if ! type module >/dev/null 2>&1; then
    if [[ -r /usr/share/Modules/init/bash ]]; then
        . /usr/share/Modules/init/bash
    elif [[ -r /etc/profile.d/modules.sh ]]; then
        . /etc/profile.d/modules.sh
    fi
fi

if type module >/dev/null 2>&1; then
    module unload innovus >/dev/null 2>&1 || true
    module load   innovus/21.1
fi

# Signal to run_invs.tcl which floorplan-initialization path to use.
# PHY_SYNTH=1 means: load the pre-synth placed DEF, then overlay the
# evaluated macro_placement.tcl on top of it. This is the macro-placement
# evaluation flow.
export PHY_SYNTH=1

mkdir -p log
innovus -64 -overwrite -log log/innovus.log -files run_invs.tcl
