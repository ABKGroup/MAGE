# MAGE / VLM Macro-Placement Solutions (NG45)

This directory ships the **macro-placement solution DEFs** produced by
*MAGE* (the VLM-driven macro placer described in the manuscript) on the
NanGate45 (NG45) designs. Only *MAGE*/VLM solutions are provided here — no
commercial-tool or Hier-RTLMP baselines.

Each file is a floorplan DEF with the hard macros placed
(`defOut -floorplan`), i.e. the macro-placement hand-off that is then fed to
the commercial place-and-route flow for evaluation. The standard-cell
placement and routing are *not* included; only the macro locations.

## How each solution was selected

Every *MAGE* run is evaluated end-to-end through the commercial flow, and the
post-route metrics are written to `<design>_DETAILS.rpt`. The solution copied
here is the run whose **`postRouteOpt` WNS and TNS** match the numbers reported
in the manuscript. We additionally confirmed the floorplan geometry
(`DIEAREA` / core box) for the rectilinear cutout cases. The verification
columns below are read directly from each run's `postRouteOpt` row.

> Metric note: in `*_DETAILS.rpt`, `WS` is in ns (e.g. `-0.081` = WNS −81 ps),
> `TNS` is in ns, and `Wirelength` is in nm (e.g. `4424162` ≈ 4424 mm of rWL).

## Design name mapping

| Folder | Design | DEF file |
|---|---|---|
| `ariane`  | Ariane (RISC-V core)               | `ariane_fp_placed_macros.def` |
| `bp`      | BP — BlackParrot quad-core (`bsg_chip`) | `bsg_chip_fp_placed_macros.def` |
| `mempool` | MemPool (`mempool_group`)          | `mempool_group_fp_placed_macros.def` |

## Directory layout & provenance

```
results/NG45/
├── main_full_MAGE/        # Full MAGE: WITH vision + WITH knowledge corpus
│   ├── ariane/            # ← NG45/ariane/run1_llm_eval_030526_092659
│   ├── bp/                # ← NG45/bp_quad/run_llm_eval_240226_022132
│   └── mempool/           # ← NG45/mempool/run2_llm_eval_031226_131742
├── ablation_no_vision/    # MAGE∖V : visual feedback disabled
│   ├── ariane/            # ← NG45/ariane/run1_no_vission_llm_eval_031326_154358
│   └── bp/                # ← NG45/bp_quad/run1_no_vission_llm_eval_031326_183345
├── ablation_no_corpus/    # MAGE∖K : knowledge corpus disabled
│   ├── ariane/            # ← NG45/ariane/run_llm_eval_030326_010121
│   └── bp/                # ← NG45/bp_quad/run_llm_eval_110226_094519
└── rectilinear_cutout/    # Dense rectilinear floorplans (>70% utilization)
    ├── ariane_HV/         # ← NG45/ariane/run_llm_eval_280226_045626
    ├── ariane_mixed/      # ← NG45/ariane/run1_cutout1_llm_eval_030626_214529
    ├── bp_HV/             # ← NG45/bp_quad/run_llm_eval_270226_114944
    └── bp_mixed/          # ← NG45/bp_quad/run_llm_eval_070326_202413
```

## Verified post-route metrics

Values are the `postRouteOpt` row of the source run's `*_DETAILS.rpt`. "Paper"
is the corresponding value in the manuscript (rWL in mm, Pwr in mW, WNS in ps,
TNS in ns).

### Main results — full *MAGE* (with vision + with corpus)

| Design | rWL | Pwr | WNS | TNS | Paper (rWL/Pwr/WNS/TNS) |
|---|---|---|---|---|---|
| Ariane  | 4424   | 832.9  | −81 | −32.7   | 4424 / 832 / −81 / −32.7 |
| BP      | 26987  | 4479.9 | −88 | −139.8  | 26987 / 4479 / −88 / −139.7 |
| MemPool | 107309 | 2636.3 | −32 | −0.8    | 107309 / 2636 / −32 / −0.8 |

### Ablation — *MAGE*∖V (visual feedback disabled)

| Design | rWL | Pwr | WNS | TNS | Paper (rWL/Pwr/WNS/TNS) |
|---|---|---|---|---|---|
| Ariane | 4628  | 839.3  | −119 | −109.0 | 4628 / 839 / −119 / −109.0 |
| BP     | 27145 | 4475.5 | −122 | −221.9 | 27145 / 4475 / −122 / −221.9 |

### Ablation — *MAGE*∖K (knowledge corpus disabled)

| Design | rWL | Pwr | WNS | TNS | Paper (rWL/Pwr/WNS/TNS) |
|---|---|---|---|---|---|
| Ariane | 4536  | 835.6  | −99  | −60.2  | 4536 / 836 / −99 / −60.2 |
| BP     | 28056 | 4491.9 | −132 | −258.1 | 28056 / 4492 / −132 / −258.0 |

### Rectilinear cutout (>70% utilization)

`HV` = horizontal-and-vertical convexity; `Mixed` = horizontal top, vertical
bottom. Floorplan geometry confirmed to match the rectilinear `DIEAREA`.

| Design | Type | rWL | Pwr | WNS | TNS | Paper (rWL/Pwr/WNS/TNS) |
|---|---|---|---|---|---|---|
| Ariane | HV    | 4859  | 829.7  | −105 | −70.1     | 4859 / 829 / −105 / −70.1 |
| Ariane | Mixed | 4934  | 843.5  | −112 | −94.0     | 4934 / 843.5 / −112 / −94.0 |
| BP     | HV    | 32757 | 4594.3 | −123 | −325.8    | 32757 / 4597 / −123 / −326.9 |
| BP     | Mixed | 32252 | 4633.1 | −354 | −11959.2  | 32252 / 4633 / −354 / −11959.2 |

## Reusing a solution

To replay a placement in the commercial flow, read the matching technology
LEF/libs and the design netlist, then load the macro placement:

```tcl
# Innovus
defIn results/NG45/main_full_MAGE/ariane/ariane_fp_placed_macros.def
```

The DEF carries the die area, rows, and macro `COMPONENTS` with `FIXED`
placement; standard cells are left unplaced for the downstream flow.
