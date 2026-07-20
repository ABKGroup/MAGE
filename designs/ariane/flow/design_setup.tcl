# This script was written and developed by ABKGroup students at UCSD. However, the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

# ---------------------------------------------------------------------------
# Ariane design setup. Paths resolve via the VLM_MP_ROOT environment
# variable; run_eval.sh sets this from the Git repo root.
# ---------------------------------------------------------------------------

if {![info exists ::env(VLM_MP_ROOT)]} {
    puts "ERROR: VLM_MP_ROOT environment variable is not set."
    puts "       Run via designs/ariane/scripts/run_eval.sh, which sets it."
    exit 1
}

set VLM_MP_ROOT   $::env(VLM_MP_ROOT)
set ARIANE_ROOT   ${VLM_MP_ROOT}/designs/ariane

set DESIGN        ariane

# SDC comes from the checked-in synth_handoff (decompressed locally by
# extract_data.sh). Override via $sdc in mmmc_setup.tcl / run_invs.tcl
# if you prefer a different corner.
set sdc           ${ARIANE_ROOT}/synth_handoff/${DESIGN}.CON.sdc

# Floorplan DEF for initialization.
# PHY_SYNTH=1  : placed-macros DEF from synth_handoff (macro-placement eval).
# PHY_SYNTH=0  : clean floorplan DEF from designs/ariane/floorplan/.
if {[info exist ::env(PHY_SYNTH)] && $::env(PHY_SYNTH) == 1} {
    set floorplan_def ${ARIANE_ROOT}/synth_handoff/${DESIGN}.def
} else {
    set floorplan_def ${ARIANE_ROOT}/floorplan/ariane133_fp.def
}

# Synthesis effort (unused by the macro-placement eval, kept for parity).
set GEN_EFF       medium
set MAP_EFF       high

set SITE          "FreePDK45_38x28_10R_NP_162NW_34O"
set HALO_WIDTH    5
set TOP_ROUTING_LAYER 10
