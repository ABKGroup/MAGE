# Ariane (NanGate45)

Reference design: Ariane, RISC-V core (133 macros). Physical-design flow
uses Cadence Innovus 21.1 on the NanGate45 open-cell library.

## Contents

| Path | Committed? | Notes |
|---|---|---|
| `data/ariane_*.csv.gz`           | **yes** | Extracted by `scripts/extract_data.sh` into sibling `.csv` files (gitignored) consumed by the phase-1 parser |
| `synth_handoff/ariane.v.gz`      | **no** | Post-synthesis netlist — generate with the [MacroPlacement](https://github.com/TILOS-AI-Institute/MacroPlacement) flow; not shipped |
| `synth_handoff/ariane.CON.sdc.gz`| **no** | Timing constraints — generate with the MacroPlacement flow; not shipped |
| `synth_handoff/ariane.def.gz`    | **no** | Placed-macros DEF used as the starting floorplan — generate with the MacroPlacement flow; not shipped |
| `floorplan/ariane133_fp.def.gz`  | **yes** | Clean floorplan DEF (no macros placed) |
| `enablement/lib,lef,qrc`         | **yes** | Ariane-only subset of NanGate45 technology files |
| `flow/*.tcl, run.sh`             | **yes** | Innovus evaluation flow |
| `flow/util/*.tcl`                | **yes** | Support procs (`extract_report`, `pdn_config`, …) |
| `scripts/extract_data.sh`        | **yes** | Unpacks the committed `.gz` payloads locally |
| `scripts/pack_data.sh`           | **yes** | Author-side: re-packs raw files into `.gz` |
| `scripts/run_eval.sh`            | **yes** | Orchestrator invoked by `run_parallel.py` |
| `ref_cmp/` (CMP baseline)        | **no** | CMP reference run (`eGR.rpt`, `invs_mp.{congestion,density}.gif`) — not shipped; provide your own under `cmp_dir` to enable the analysis phase |
| `data/*.csv`, `synth_handoff/{ariane.v,.CON.sdc,.def}`, `floorplan/*.def` | **no** (gitignored) | Extracted locally for fast iteration |

Total committed payload ≈ 11 MB (7 MB enablement + 4 MB compressed CSV data).

## One-time setup

```bash
cd VLM-MP
bash designs/ariane/scripts/extract_data.sh
# Optional sanity: confirm raw files are present
ls designs/ariane/data designs/ariane/synth_handoff designs/ariane/floorplan
```

`extract_data.sh` is idempotent — rerunning only re-extracts when the `.gz`
is newer than its extracted sibling.

## Running the full pipeline

From the repo root:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
python3 prompts/run_parallel.py --config configs/run_ariane.json
```

Outputs land under `runs/ariane/` (created on demand, gitignored).

## Running the Innovus evaluation standalone

To re-score an existing `macro_placement.tcl` without rerunning the LLM
stages:

```bash
bash designs/ariane/scripts/run_eval.sh \
    /path/to/macro_placement.tcl \
    /path/to/scratch_run_dir
```

The script copies `designs/ariane/flow/` into `<scratch_run_dir>/eval_run/`,
symlinks the supplied `macro_placement.tcl` into that directory, and launches
`innovus` in-place. Reports land in `<scratch_run_dir>/eval_run/` per the
standard flow (`*_DETAILS.rpt`, `summaryReport/`, `llm_eval/`, `visual_place/`).

## Expected artefacts after a run

From `flow/run_invs.tcl`:

- `summaryReport/` — Innovus timing/power summaries at each stage.
- `llm_eval/` — PPA CSV snapshot for the LLM scoring step.
- `visual_place/` — `dumpPictures` snapshots of the placement.
- `eGR.rpt` — early global-route congestion.
- `enc/ariane_floorplan.enc`, `enc/ariane_placed.enc` — Innovus checkpoints.
- `def/ariane.def`, `def/ariane_fp_placed_macros.def` — output DEFs.
- `ariane_DETAILS.rpt` — one-line PPA summary appended by `extract_report.tcl`.

## Regenerating the committed data

If you update a source CSV / netlist / DEF:

```bash
# 1. Place the new raw file at the same path under designs/ariane/.
# 2. Re-pack:
bash designs/ariane/scripts/pack_data.sh
# 3. Commit the .gz files:
git add designs/ariane/{data,floorplan}/*.gz
git commit -m "Refresh Ariane data"
```

## CMP reference (analysis phase)

`configs/run_ariane.json` sets `cmp_dir` to `designs/ariane/ref_cmp/`. During
the analysis / reflection phases, `run_parallel.py` invokes
`prompts/generic_analysis.py --ref-dir <cmp_dir>` to compute Ariane-vs-CMP
deltas (eGR wirelength/congestion, HPWL, group centroid distances, …).

To minimise committed payload, `ref_cmp/eval_run/llm_eval/` holds **symlinks**
(created by `extract_data.sh`) that point at `designs/ariane/data/*.csv`. The
CMP run's CSVs are byte-identical to the design input CSVs, so we avoid
duplicating ≈ 35 MB of data.

The `ref_cmp/` baseline (`eGR.rpt` and the `invs_mp.{congestion,density}.gif`
visual references) is **not shipped** in this repo. Generate it by running the
Ariane evaluation flow once and pointing `cmp_dir` at the resulting run, or
remove `cmp_dir` from the config to skip the analysis phase entirely (see
`run_parallel.py`).

## Known limitations

- `flow/util/write_required_def.tcl` sources `../../../../util/place_pin.tcl`
  when fixed IO pins are detected. That path is a leftover from the upstream
  MacroPlacement flow and is not shipped here. Designs with pre-fixed pin
  placement will fail; Ariane's default flow does not hit this branch.

## EDA tool setup

`flow/run.sh` loads Innovus via environment modules — it runs the equivalent
of:

```bash
module load genus/21.1
module load innovus/21.1
```

Tested on UCSD's ABKGroup cluster where these module names resolve to
Cadence Innovus 21.1. The script auto-detects and sources the modules
init file (`/usr/share/Modules/init/bash` or `/etc/profile.d/modules.sh`)
if `module` is not already a shell function.

**If your site uses a different module name** (e.g. `cadence/innovus-21.1`),
edit the `module load` lines in `designs/ariane/flow/run.sh`.

**If your site does not use environment modules at all**, just ensure the
`innovus` binary is on `PATH` before invoking `run_parallel.py` /
`run_eval.sh`. The `module` block in `run.sh` is skipped when the `module`
function is unavailable, so a preloaded PATH works too.
