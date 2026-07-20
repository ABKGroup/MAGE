# This script was written and developed by ABKGroup students at UCSD. However, the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

# ---------------------------------------------------------------------------
# Library / LEF / QRC setup for Ariane on NanGate45.
# All paths resolve under ${VLM_MP_ROOT}/designs/ariane/enablement/.
# ---------------------------------------------------------------------------

if {![info exists ::env(VLM_MP_ROOT)]} {
    puts "ERROR: VLM_MP_ROOT environment variable is not set."
    exit 1
}

set VLM_MP_ROOT $::env(VLM_MP_ROOT)
set ENB_ROOT    ${VLM_MP_ROOT}/designs/ariane/enablement

set libdir      ${ENB_ROOT}/lib
set lefdir      ${ENB_ROOT}/lef
set qrcdir      ${ENB_ROOT}/qrc

set_db init_lib_search_path [list ${libdir} ${lefdir}]

set libworst "
    ${libdir}/NangateOpenCellLibrary_typical.lib \
    ${libdir}/fakeram45_256x16.lib \
    ${libdir}/fakeram45_256x64.lib \
"

set libbest "
    ${libdir}/NangateOpenCellLibrary_typical.lib \
    ${libdir}/fakeram45_256x16.lib \
    ${libdir}/fakeram45_256x64.lib \
"

set lefs "
    ${lefdir}/NangateOpenCellLibrary.tech.lef \
    ${lefdir}/NangateOpenCellLibrary.macro.mod.lef \
    ${lefdir}/fakeram45_256x16.lef \
    ${lefdir}/fakeram45_256x64.lef \
"

set qrc_max "${qrcdir}/NG45.tch"
set qrc_min "${qrcdir}/NG45.tch"

setDesignMode -process 45
