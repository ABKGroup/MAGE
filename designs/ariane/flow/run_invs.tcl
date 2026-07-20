# This script was written and developed by ABKGroup students at UCSD. However, the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

# ---------------------------------------------------------------------------
# Ariane macro-placement evaluation flow.
# Sources lib_setup.tcl + design_setup.tcl for paths (both use VLM_MP_ROOT).
# The orchestrator (designs/ariane/scripts/run_eval.sh) symlinks the
# evaluated macro_placement.tcl into the current working directory before
# invoking innovus.
# ---------------------------------------------------------------------------

if {![info exists ::env(VLM_MP_ROOT)]} {
    puts "ERROR: VLM_MP_ROOT is not set. Invoke via scripts/run_eval.sh."
    exit 1
}
set VLM_MP_ROOT   $::env(VLM_MP_ROOT)
set ARIANE_ROOT   ${VLM_MP_ROOT}/designs/ariane
set FLOW_DIR      ${ARIANE_ROOT}/flow
set UTIL_DIR      ${FLOW_DIR}/util

source ${FLOW_DIR}/lib_setup.tcl
source ${FLOW_DIR}/design_setup.tcl

# Synthesis handoff (netlist + SDC + post-synth DEF).
set handoff_dir   ${ARIANE_ROOT}/synth_handoff
set netlist       ${handoff_dir}/${DESIGN}.v

source ${FLOW_DIR}/mmmc_setup.tcl

setMultiCpuUsage -localCpu 16

set rptDir summaryReport/
set encDir enc/
file mkdir $rptDir
file mkdir $encDir

# Power nets
set init_pwr_net VDD
set init_gnd_net VSS

set init_verilog              "$netlist"
set init_design_netlisttype   "Verilog"
set init_design_settop        1
set init_top_cell             "$DESIGN"
set init_lef_file             "$lefs"

# MCMM setup
init_design -setup {WC_VIEW} -hold {BC_VIEW}
set_power_analysis_mode -leakage_power_view WC_VIEW -dynamic_power_view WC_VIEW

set_interactive_constraint_modes {CON}
setAnalysisMode -reset
setAnalysisMode -analysisType onChipVariation -cppr both

clearGlobalNets
globalNetConnect VDD -type pgpin -pin VDD -inst * -override
globalNetConnect VSS -type pgpin -pin VSS -inst * -override
globalNetConnect VDD -type tiehi -inst * -override
globalNetConnect VSS -type tielo -inst * -override

setOptMode -powerEffort low -leakageToDynamicRatio 0.5
setGenerateViaMode -auto true
generateVias
createBasicPathGroups -expanded

## Generate the floorplan ##
if {[info exist ::env(PHY_SYNTH)] && $::env(PHY_SYNTH) == 1} {
    # Macro-placement evaluation path: start from the placed-macros DEF
    # from synth_handoff, clear all placements, then apply the evaluated
    # macro_placement.tcl supplied by the orchestrator.
    defIn ${handoff_dir}/${DESIGN}.def
    unplaceAllInsts
    deleteHaloFromBlock -allBlock
    source ${UTIL_DIR}/invs_utils.tcl
    source macro_placement.tcl
    dbset [dbget top.insts.cell.subClass block -p2 -e ].pStatus placed
    checkFPlan -outFile fplan.rpt
    dbset [dbget top.insts.cell.subClass block -p2 -e ].pStatus fixed
    addHaloToBlock -allMacro $HALO_WIDTH $HALO_WIDTH $HALO_WIDTH $HALO_WIDTH
} else {
    defIn $floorplan_def
    addHaloToBlock -allMacro $HALO_WIDTH $HALO_WIDTH $HALO_WIDTH $HALO_WIDTH
    place_design -concurrent_macros
    refine_macro_place
}

### Write postSynth report header ###
echo "Physical Design Stage, Core Area (um^2), Standard Cell Area (um^2), Macro Area (um^2), Total Power (mW), Wirelength(um), WS(ns), TNS(ns), Congestion(H), Congestion(V)" > ${DESIGN}_DETAILS.rpt
source ${UTIL_DIR}/extract_report.tcl

### Write out the def files ###
source ${UTIL_DIR}/write_required_def.tcl

### Add power plan ###
source ${UTIL_DIR}/pdn_config.tcl

saveDesign ${encDir}/${DESIGN}_floorplan.enc

setPlaceMode -place_detail_legalization_inst_gap 1
setFillerMode -fitGap true
setDesignMode -topRoutingLayer $TOP_ROUTING_LAYER
setDesignMode -bottomRoutingLayer 2

place_design
saveDesign $encDir/${DESIGN}_placed.enc

earlyGlobalRoute > eGR.rpt
write_all_details llm_eval
dumpPictures -fullScreen -dir visual_place -prefix invs_mp

exit
