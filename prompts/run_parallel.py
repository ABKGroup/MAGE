#!/usr/bin/env python3
"""
Parallel VLM-MP Run Orchestrator (Tournament Mode)
Launches N parallel Claude Code runs for macro placement, ranks by routed
wirelength, replicates top solutions, and iterates with analysis/reflection.
"""

import argparse
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


class TeeStream:
    """Write to both the original stream and a log file."""

    def __init__(self, stream, log_file):
        self.stream = stream
        self.log_file = log_file

    def write(self, data):
        self.stream.write(data)
        self.log_file.write(data)

    def flush(self):
        self.stream.flush()
        self.log_file.flush()


def parse_args():
    parser = argparse.ArgumentParser(
        description="Launch parallel VLM-MP Claude Code runs (tournament mode)"
    )
    parser.add_argument("--config", type=str, help="Path to JSON config file")
    parser.add_argument("--design", type=str, help="Design name")
    parser.add_argument("--design_dir", type=str, help="Path to design input dir")
    parser.add_argument("--output_dir", type=str, help="Path to output base dir")
    parser.add_argument("--eval_script", type=str, help="Path to evaluation script")
    parser.add_argument(
        "--prompt_dir",
        type=str,
        default=None,
        help="Path to prompt directory (default: script directory)",
    )
    parser.add_argument(
        "--n", type=int, default=5, help="Number of parallel variants (default: 5)"
    )
    parser.add_argument(
        "--cmp_dir",
        type=str,
        default=None,
        help="Path to reference/comparison directory for analysis",
    )
    parser.add_argument(
        "--channel_width",
        type=int,
        default=20,
        help="Channel spacing between macro stacks (default: 20)",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=1,
        help="Number of tournament iteration cycles (default: 1)",
    )
    parser.add_argument(
        "--top_n",
        type=int,
        default=2,
        help="Number of top variants to analyze after ranking (default: 2)",
    )
    parser.add_argument(
        "--replication",
        type=str,
        default=None,
        help="JSON list of replication counts per top variant (e.g. '[3,2]')",
    )
    parser.add_argument(
        "--placement_timeout_s",
        type=int,
        default=7200,
        help="Max seconds to wait on a placement Claude process before "
             "terminating it and proceeding with whatever is on disk "
             "(default: 7200 = 2h). Set to 0 to disable.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Create directories and MAIN.md files without launching Claude",
    )
    args = parser.parse_args()

    # Load config file if provided
    config = {}
    if args.config:
        with open(args.config) as f:
            config = json.load(f)

        # Expand ${VAR} / $VAR in every string value in the config so
        # users can write portable paths (e.g. "${VLM_MP_ROOT}/designs/...").
        # If VLM_MP_ROOT is not set in the env, default it to the directory
        # two levels up from the config file (typically the repo root).
        if "VLM_MP_ROOT" not in os.environ:
            cfg_dir = os.path.dirname(os.path.abspath(args.config))
            os.environ["VLM_MP_ROOT"] = os.path.abspath(
                os.path.join(cfg_dir, os.pardir))

        def _expand(v):
            if isinstance(v, str):
                return os.path.expandvars(v)
            if isinstance(v, list):
                return [_expand(x) for x in v]
            if isinstance(v, dict):
                return {k: _expand(x) for k, x in v.items()}
            return v
        config = _expand(config)

    # CLI args override config values
    design = args.design or config.get("design")
    design_dir = args.design_dir or config.get("design_dir")
    output_dir = args.output_dir or config.get("output_dir")
    eval_script = args.eval_script or config.get("eval_script")
    prompt_dir = args.prompt_dir or config.get("prompt_dir")
    cmp_dir = args.cmp_dir or config.get("cmp_dir")
    n = args.n if args.n != 5 or "n" not in config else config.get("n", 5)
    channel_width = (
        args.channel_width
        if args.channel_width != 20 or "channel_width" not in config
        else config.get("channel_width", 20)
    )
    iterations = (
        args.iterations
        if args.iterations != 1 or "iterations" not in config
        else config.get("iterations", 1)
    )
    top_n = (
        args.top_n
        if args.top_n != 2 or "top_n" not in config
        else config.get("top_n", 2)
    )
    placement_timeout_s = (
        args.placement_timeout_s
        if args.placement_timeout_s != 7200 or "placement_timeout_s" not in config
        else config.get("placement_timeout_s", 7200)
    )

    # Parse replication
    replication = None
    if args.replication:
        replication = json.loads(args.replication)
    elif "replication" in config:
        replication = config["replication"]

    # Default prompt_dir to script directory
    if not prompt_dir:
        prompt_dir = str(Path(__file__).resolve().parent)

    # Default replication: distribute evenly across top_n
    if replication is None:
        base = n // top_n
        remainder = n % top_n
        replication = [base + (1 if i < remainder else 0) for i in range(top_n)]

    # Validate required fields
    missing = []
    if not design:
        missing.append("design")
    if not design_dir:
        missing.append("design_dir")
    if not output_dir:
        missing.append("output_dir")
    if not eval_script:
        missing.append("eval_script")
    if missing:
        parser.error(f"Missing required arguments: {', '.join(missing)}")

    # Validate replication
    if len(replication) != top_n:
        parser.error(f"len(replication)={len(replication)} must equal top_n={top_n}")
    if sum(replication) != n:
        parser.error(f"sum(replication)={sum(replication)} must equal n={n}")

    return {
        "design": design,
        "design_dir": os.path.abspath(design_dir),
        "output_dir": os.path.abspath(output_dir),
        "eval_script": os.path.abspath(eval_script),
        "prompt_dir": os.path.abspath(prompt_dir),
        "n": n,
        "channel_width": channel_width,
        "iterations": iterations,
        "top_n": top_n,
        "replication": replication,
        "cmp_dir": os.path.abspath(cmp_dir) if cmp_dir else None,
        "placement_timeout_s": placement_timeout_s,
        "dry_run": args.dry_run,
    }


def generate_main_md(prompt_dir, config, variant_output_dir):
    """Read MAIN.md from prompt_dir and apply substitutions."""
    main_md_path = os.path.join(prompt_dir, "MAIN.md")
    with open(main_md_path) as f:
        content = f.read()

    # Replace design configuration fields
    content = re.sub(
        r"^(Design:\s*).*$",
        rf"\g<1>{config['design']}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Design Dir:\s*).*$",
        rf"\g<1>{config['design_dir']}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Output Dir:\s*).*$",
        rf"\g<1>{variant_output_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Channel Width:\s*).*$",
        rf"\g<1>{config['channel_width']}",
        content,
        count=1,
        flags=re.MULTILINE,
    )

    return content


def generate_main_md_with_context(prompt_dir, config, variant_output_dir, input_context):
    """Read MAIN.md and apply substitutions including Input Context."""
    content = generate_main_md(prompt_dir, config, variant_output_dir)
    content = re.sub(
        r"^(Input Context:\s*).*$",
        rf"\g<1>{input_context}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    return content


def generate_analysis_md(prompt_dir, design, target_run_dir, cmp_dir):
    """Read ANALYSIS.md from prompt_dir and apply substitutions."""
    analysis_md_path = os.path.join(prompt_dir, "ANALYSIS.md")
    with open(analysis_md_path) as f:
        content = f.read()

    content = re.sub(
        r"^(Design:\s*).*$",
        rf"\g<1>{design}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Target Run Dir:\s*).*$",
        rf"\g<1>{target_run_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Reference Dir:\s*).*$",
        rf"\g<1>{cmp_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    script_path = os.path.join(prompt_dir, "generic_analysis.py")
    content = re.sub(
        r"^(Analysis Script:\s*).*$",
        rf"\g<1>{script_path}",
        content,
        count=1,
        flags=re.MULTILINE,
    )

    return content


def generate_reflection_md(prompt_dir, design, current_run_dir, prev_run_dir,
                           cmp_dir, prev_suggestion_path):
    """Read REFLECTION.md from prompt_dir and apply substitutions."""
    reflection_md_path = os.path.join(prompt_dir, "REFLECTION.md")
    with open(reflection_md_path) as f:
        content = f.read()

    content = re.sub(
        r"^(Design:\s*).*$",
        rf"\g<1>{design}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Current Run Dir:\s*).*$",
        rf"\g<1>{current_run_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Previous Run Dir:\s*).*$",
        rf"\g<1>{prev_run_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Reference Dir:\s*).*$",
        rf"\g<1>{cmp_dir}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r"^(Previous Suggestion:\s*).*$",
        rf"\g<1>{prev_suggestion_path}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    script_path = os.path.join(prompt_dir, "generic_analysis.py")
    content = re.sub(
        r"^(Analysis Script:\s*).*$",
        rf"\g<1>{script_path}",
        content,
        count=1,
        flags=re.MULTILINE,
    )

    return content


def launch_claude(variant_dir, prompt_dir, log_path):
    """Launch a Claude Code process in the given variant directory."""
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        [
            "claude",
            "-p",
            "Follow MAIN.md",
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "--add-dir",
            prompt_dir,
        ],
        cwd=variant_dir,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    return proc, log_file


def launch_claude_with_prompt(variant_dir, prompt_dir, log_path, prompt):
    """Launch a Claude Code process with a custom prompt."""
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        [
            "claude",
            "-p",
            prompt,
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "--add-dir",
            prompt_dir,
        ],
        cwd=variant_dir,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    return proc, log_file


def parse_claude_output(log_path):
    """Try to extract session info from Claude's JSON output."""
    try:
        with open(log_path) as f:
            content = f.read().strip()
        # Claude outputs JSON; try to parse the last JSON object
        # The output may have multiple lines; find the last valid JSON
        for line in reversed(content.split("\n")):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    return data.get("session_id"), data
                except json.JSONDecodeError:
                    continue
    except Exception:
        pass
    return None, {}


def write_claude_summary(claude_data, summary_path, json_path=None):
    """Write a human-readable summary and optional pretty-printed JSON."""
    if not claude_data:
        return

    # Pretty-print the full JSON
    if json_path:
        try:
            with open(json_path, "w") as f:
                json.dump(claude_data, f, indent=2)
        except Exception:
            pass

    # Build human-readable summary
    status = claude_data.get("subtype", "unknown")
    session_id = claude_data.get("session_id", "unknown")
    duration_ms = claude_data.get("duration_ms", 0)
    api_duration_ms = claude_data.get("duration_api_ms", 0)
    num_turns = claude_data.get("num_turns", 0)
    cost = claude_data.get("total_cost_usd", 0)
    stop_reason = claude_data.get("stop_reason") or "(none)"
    result_text = claude_data.get("result", "")

    usage = claude_data.get("usage", {})
    input_tokens = usage.get("input_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    cache_read = usage.get("cache_read_input_tokens", 0)
    cache_create = usage.get("cache_creation_input_tokens", 0)

    model_usage = claude_data.get("modelUsage", {})
    model = ", ".join(model_usage.keys()) if model_usage else "unknown"

    dur_s = duration_ms / 1000
    api_s = api_duration_ms / 1000

    lines = [
        "=== Claude Run Summary ===",
        f"Status:       {status}",
        f"Session ID:   {session_id}",
        f"Duration:     {dur_s:.1f}s ({dur_s/60:.1f} min)",
        f"API Duration: {api_s:.1f}s ({api_s/60:.1f} min)",
        f"Turns:        {num_turns}",
        f"Cost:         ${cost:.2f}",
        f"Model:        {model}",
        f"Stop Reason:  {stop_reason}",
        "",
        "--- Token Usage ---",
        f"Input:         {input_tokens:>10,}",
        f"Cache Read:    {cache_read:>10,}",
        f"Cache Create:  {cache_create:>10,}",
        f"Output:        {output_tokens:>10,}",
        "",
        "--- Result ---",
        result_text,
    ]

    try:
        with open(summary_path, "w") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def launch_eval(eval_script, tcl_path, eval_dir, eval_log_path):
    """Launch evaluation script."""
    log_file = open(eval_log_path, "w")
    proc = subprocess.Popen(
        ["bash", eval_script, tcl_path, eval_dir],
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    return proc, log_file


def generate_analysis_prompt():
    """Build the analysis prompt for a resumed Claude session."""
    return "Follow ANALYSIS.md"


def launch_analysis(variant_dir, prompt_dir, session_id, prompt, log_path):
    """Launch an analysis Claude process resuming the given session."""
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        [
            "claude",
            "--resume",
            session_id,
            "-p",
            prompt,
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "--add-dir",
            prompt_dir,
        ],
        cwd=variant_dir,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    return proc, log_file


# ---------------------------------------------------------------------------
# WL parsing and ranking
# ---------------------------------------------------------------------------

def parse_routed_wirelength(run_dir):
    """Parse routed wirelength from eval_run/eGR.rpt.

    Looks for: [NR-eGR] Total length: 25899840um, number of vias: 8387492
    Returns total length as float, or float('inf') if missing/unparseable.
    """
    rpt_path = os.path.join(run_dir, "eval_run", "eGR.rpt")
    try:
        with open(rpt_path) as f:
            for line in f:
                m = re.search(r'\[NR-eGR\]\s*Total length:\s*([\d.]+)\s*um', line)
                if m:
                    return float(m.group(1))
    except (OSError, IOError):
        pass
    return float('inf')


def rank_and_select(stage_variants, stage_results, top_n):
    """Rank variants by routed wirelength and return top_n.

    Args:
        stage_variants: list of variant dicts with 'id', 'dir', 'run_dir' keys
        stage_results: dict vid -> result dict
        top_n: number of top variants to select

    Returns:
        List of (vid, wl) tuples sorted ascending (best first), length <= top_n.
    """
    wl_list = []
    for v in stage_variants:
        vid = v["id"]
        r = stage_results.get(vid, {})
        if r.get("eval1_exit_code") != 0:
            continue
        wl = parse_routed_wirelength(v["run_dir"])
        wl_list.append((vid, wl))

    wl_list.sort(key=lambda x: x[1])
    selected = wl_list[:top_n]

    print(f"\n--- WL Ranking ---")
    for rank, (vid, wl) in enumerate(wl_list, 1):
        marker = " <-- selected" if rank <= top_n else ""
        wl_str = f"{wl:.0f}" if wl != float('inf') else "inf"
        print(f"  #{rank}: variant{vid} WL={wl_str}{marker}")

    return selected


def build_replication_map(ranked, replication, stage_variants):
    """Build mapping from new variant IDs to parent variants.

    Args:
        ranked: list of (vid, wl) tuples from rank_and_select
        replication: list of ints, how many copies per ranked variant
        stage_variants: list of variant dicts from the source stage

    Returns:
        parent_map: dict new_vid -> {
            "parent_vid": int,
            "parent_dir": str,
            "parent_run_dir": str,
            "suggestion_path": str (analysis_suggestion.md)
        }
    """
    parent_map = {}
    new_vid = 1
    # Build lookup from vid to variant dict
    sv_by_id = {v["id"]: v for v in stage_variants}

    for i, (parent_vid, _wl) in enumerate(ranked):
        copies = replication[i]
        parent_v = sv_by_id[parent_vid]
        suggestion_path = os.path.join(parent_v["run_dir"], "analysis_suggestion.md")
        for _ in range(copies):
            parent_map[new_vid] = {
                "parent_vid": parent_vid,
                "parent_dir": parent_v["dir"],
                "parent_run_dir": parent_v["run_dir"],
                "suggestion_path": suggestion_path,
            }
            new_vid += 1

    return parent_map


def build_reflection_parent_map(stage_variants, stage_results):
    """Build 1:1 mapping from next iter's .1 variants to this iter's .2 reflection suggestions.

    iter{X+1}.1/variant{i} uses iter{X}.2/variant{i}'s reflection_suggestion.md.
    """
    parent_map = {}
    for v in stage_variants:
        vid = v["id"]
        r = stage_results.get(vid, {})
        suggestion_path = os.path.join(v["run_dir"], "reflection_suggestion.md")
        parent_map[vid] = {
            "parent_vid": vid,
            "parent_dir": v["dir"],
            "parent_run_dir": v["run_dir"],
            "suggestion_path": suggestion_path,
            "has_suggestion": r.get("reflection_exit_code") == 0
                              and os.path.exists(suggestion_path),
        }
    return parent_map


# ---------------------------------------------------------------------------
# Stage runners
# ---------------------------------------------------------------------------

def _create_stage_variants(stage_dir, n):
    """Create variant directories for a stage and return variant list."""
    variants = []
    for i in range(1, n + 1):
        variant_dir = os.path.join(stage_dir, f"variant{i}")
        run_dir = os.path.join(variant_dir, "run1")
        os.makedirs(run_dir, exist_ok=True)
        variants.append({
            "id": i,
            "dir": variant_dir,
            "run_dir": run_dir,
        })
    return variants


def _launch_and_monitor_placements(stage_variants, procs_info, results, eval_script,
                                   placement_timeout_s=0):
    """Monitor placement processes, launch evals on completion.

    Args:
        stage_variants: list of variant dicts
        procs_info: dict vid -> {"proc", "log_file", "start_time", "log_path"}
        results: dict vid -> result dict (mutated)
        eval_script: path to eval script
        placement_timeout_s: if > 0, terminate any placement process still
            running after this many seconds so the orchestrator can proceed
            with eval on whatever artifacts are on disk. 0 disables.
    """
    sv_by_id = {v["id"]: v for v in stage_variants}
    completed = set()
    eval_procs = {}
    timed_out = set()

    print(f"\nMonitoring {len(procs_info)} placement processes...")

    while len(completed) < len(procs_info):
        for vid, info in procs_info.items():
            if vid in completed:
                continue
            ret = info["proc"].poll()
            if ret is None and placement_timeout_s and vid not in timed_out:
                elapsed = (datetime.now() - info["start_time"]).total_seconds()
                if elapsed > placement_timeout_s:
                    timed_out.add(vid)
                    print(
                        f"  variant{vid}: TIMEOUT after {elapsed:.0f}s "
                        f"(> {placement_timeout_s}s) — terminating PID {info['proc'].pid}"
                    )
                    try:
                        info["proc"].terminate()
                        try:
                            info["proc"].wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            info["proc"].kill()
                    except Exception as e:
                        print(f"  variant{vid}: terminate error: {e}")
                    ret = info["proc"].poll()
            if ret is not None:
                completed.add(vid)
                end_time = datetime.now()
                info["log_file"].close()

                v = sv_by_id[vid]
                session_id, claude_data = parse_claude_output(info["log_path"])
                write_claude_summary(
                    claude_data,
                    os.path.join(v["dir"], "claude_summary.txt"),
                    json_path=os.path.join(v["dir"], "claude_log.json"),
                )

                usage = claude_data.get("usage", {})
                model_usage = claude_data.get("modelUsage", {})
                session_info = {
                    "variant": vid,
                    "session_id": session_id,
                    "exit_code": ret,
                    "start_time": info["start_time"].isoformat(),
                    "end_time": end_time.isoformat(),
                    "pid": info["proc"].pid,
                    "cost_usd": claude_data.get("total_cost_usd"),
                    "num_turns": claude_data.get("num_turns"),
                    "duration_ms": claude_data.get("duration_ms"),
                    "duration_api_ms": claude_data.get("duration_api_ms"),
                    "model": ", ".join(model_usage.keys()) if model_usage else None,
                    "stop_reason": claude_data.get("stop_reason"),
                    "input_tokens": usage.get("input_tokens"),
                    "output_tokens": usage.get("output_tokens"),
                    "cache_read_tokens": usage.get("cache_read_input_tokens"),
                    "cache_creation_tokens": usage.get("cache_creation_input_tokens"),
                }
                with open(os.path.join(v["dir"], "session_info.json"), "w") as f:
                    json.dump(session_info, f, indent=2)

                results[vid] = {
                    "session_id": session_id,
                    "exit_code": ret,
                    "run1_start": info["start_time"].isoformat(),
                    "run1_end": end_time.isoformat(),
                    "run1_duration_s": (end_time - info["start_time"]).total_seconds(),
                    "timed_out": vid in timed_out,
                }

                if vid in timed_out:
                    status = f"TIMED OUT (exit {ret})"
                elif ret == 0:
                    status = "SUCCESS"
                else:
                    status = f"FAILED (exit {ret})"
                print(f"  variant{vid}: {status} (session: {session_id or 'unknown'})")

                # Launch eval
                tcl_path = os.path.join(v["run_dir"], "macro_placement.tcl")
                if os.path.exists(tcl_path):
                    print(f"  variant{vid}: TCL found, launching eval...")
                    # Wipe any pre-existing eval_run/ — the eval script does
                    # `cp -r REF_SCRIPT eval_run`, which nests the contents
                    # one level deeper if the directory already exists. The
                    # placement agent sometimes scaffolds an empty eval_run/
                    # in its initial mkdir (non-deterministic), which
                    # silently breaks the subsequent `cd eval_run && ./run.sh`.
                    eval_run_dir = os.path.join(v["run_dir"], "eval_run")
                    if os.path.isdir(eval_run_dir):
                        shutil.rmtree(eval_run_dir, ignore_errors=True)
                    eval_log = os.path.join(v["dir"], "eval.log")
                    eval_start = datetime.now()
                    ep, el = launch_eval(eval_script, tcl_path, v["run_dir"], eval_log)
                    eval_procs[vid] = {
                        "proc": ep,
                        "log_file": el,
                        "start_time": eval_start,
                    }
                    results[vid]["eval1_start"] = eval_start.isoformat()
                else:
                    print(f"  variant{vid}: No TCL, skipping eval")
                    results[vid]["tcl_exists"] = False

        if len(completed) < len(procs_info):
            time.sleep(10)

    # Wait for evals
    if eval_procs:
        print(f"\nWaiting for {len(eval_procs)} eval processes...")
        for vid, info in eval_procs.items():
            ret = info["proc"].wait()
            eval_end = datetime.now()
            info["log_file"].close()
            results[vid]["eval1_exit_code"] = ret
            results[vid]["eval1_end"] = eval_end.isoformat()
            results[vid]["eval1_duration_s"] = (
                eval_end - info["start_time"]
            ).total_seconds()
            status = "PASS" if ret == 0 else f"FAIL (exit {ret})"
            print(f"  variant{vid} eval: {status}")


def run_initial_stage(stage_dir, config, prompt_dir, eval_script, parent_map=None):
    """Run an iter{X}.1 stage: placement + eval for N variants.

    For iter1.1: no input context (fresh placement).
    For iter2.1+: input context from parent's reflection_suggestion.

    Args:
        stage_dir: path to stage directory (e.g. output_dir/iter1.1)
        config: parsed config dict
        prompt_dir: path to prompt directory
        eval_script: path to eval script
        parent_map: if provided, dict vid -> parent info with suggestion_path

    Returns:
        (stage_variants, stage_results)
    """
    n = config["n"]
    stage_name = os.path.basename(stage_dir)
    print(f"\n{'='*60}")
    print(f"  STAGE {stage_name}: Initial Placement")
    print(f"{'='*60}")

    stage_variants = _create_stage_variants(stage_dir, n)
    results = {}
    procs_info = {}

    for v in stage_variants:
        vid = v["id"]

        if parent_map and vid in parent_map and parent_map[vid].get("has_suggestion", True):
            pinfo = parent_map[vid]
            suggestion_path = pinfo["suggestion_path"]
            if os.path.exists(suggestion_path):
                # Generate MAIN.md with input context
                main_md_content = generate_main_md_with_context(
                    prompt_dir, config, v["run_dir"], pinfo["parent_run_dir"]
                )
                main_md_path = os.path.join(v["dir"], "MAIN.md")
                with open(main_md_path, "w") as f:
                    f.write(main_md_content)

                # Save parent info
                with open(os.path.join(v["dir"], "parent_info.json"), "w") as f:
                    json.dump(pinfo, f, indent=2)

                log_path = os.path.join(v["dir"], "claude.log")
                prompt = (
                    f"Follow MAIN.md. "
                    f"Use suggestions from {suggestion_path} "
                    f"to improve the macro placement."
                )
                start_time = datetime.now()
                proc, lf = launch_claude_with_prompt(v["dir"], prompt_dir, log_path, prompt)
            else:
                # No suggestion file — run fresh
                main_md_content = generate_main_md(prompt_dir, config, v["run_dir"])
                main_md_path = os.path.join(v["dir"], "MAIN.md")
                with open(main_md_path, "w") as f:
                    f.write(main_md_content)
                log_path = os.path.join(v["dir"], "claude.log")
                start_time = datetime.now()
                proc, lf = launch_claude(v["dir"], prompt_dir, log_path)
        else:
            # Fresh placement (iter1.1 or no parent)
            main_md_content = generate_main_md(prompt_dir, config, v["run_dir"])
            main_md_path = os.path.join(v["dir"], "MAIN.md")
            with open(main_md_path, "w") as f:
                f.write(main_md_content)
            log_path = os.path.join(v["dir"], "claude.log")
            start_time = datetime.now()
            proc, lf = launch_claude(v["dir"], prompt_dir, log_path)

        procs_info[vid] = {
            "proc": proc,
            "log_file": lf,
            "start_time": start_time,
            "log_path": log_path,
        }
        print(f"  variant{vid}: PID {proc.pid}")

    _launch_and_monitor_placements(
        stage_variants, procs_info, results, eval_script,
        placement_timeout_s=config.get("placement_timeout_s", 0),
    )

    return stage_variants, results


def run_replicated_stage(stage_dir, parent_map, config, prompt_dir, eval_script):
    """Run an iter{X}.2 stage: replicated placement from analysis suggestions.

    Args:
        stage_dir: path to stage directory (e.g. output_dir/iter1.2)
        parent_map: dict new_vid -> parent info with suggestion_path
        config: parsed config dict
        prompt_dir: path to prompt directory
        eval_script: path to eval script

    Returns:
        (stage_variants, stage_results)
    """
    n = config["n"]
    stage_name = os.path.basename(stage_dir)
    print(f"\n{'='*60}")
    print(f"  STAGE {stage_name}: Replicated Placement")
    print(f"{'='*60}")

    stage_variants = _create_stage_variants(stage_dir, n)
    results = {}
    procs_info = {}

    for v in stage_variants:
        vid = v["id"]
        pinfo = parent_map[vid]

        # Save parent info
        with open(os.path.join(v["dir"], "parent_info.json"), "w") as f:
            json.dump(pinfo, f, indent=2)

        suggestion_path = pinfo["suggestion_path"]

        # Generate MAIN.md with input context pointing to parent run dir
        main_md_content = generate_main_md_with_context(
            prompt_dir, config, v["run_dir"], pinfo["parent_run_dir"]
        )
        main_md_path = os.path.join(v["dir"], "MAIN.md")
        with open(main_md_path, "w") as f:
            f.write(main_md_content)

        log_path = os.path.join(v["dir"], "claude.log")
        prompt = (
            f"Follow MAIN.md. "
            f"Use suggestions from {suggestion_path} "
            f"to improve the macro placement."
        )
        start_time = datetime.now()
        proc, lf = launch_claude_with_prompt(v["dir"], prompt_dir, log_path, prompt)

        procs_info[vid] = {
            "proc": proc,
            "log_file": lf,
            "start_time": start_time,
            "log_path": log_path,
        }
        parent_label = f"(parent: variant{pinfo['parent_vid']})"
        print(f"  variant{vid}: PID {proc.pid} {parent_label}")

    _launch_and_monitor_placements(
        stage_variants, procs_info, results, eval_script,
        placement_timeout_s=config.get("placement_timeout_s", 0),
    )

    return stage_variants, results



def run_analysis_phase(stage_variants, stage_results, config, prompt_dir, cmp_dir,
                       eligible_vids):
    """Run analysis on eligible variants from a stage.

    Args:
        stage_variants: list of variant dicts
        stage_results: dict vid -> result dict (mutated)
        config: parsed config dict
        prompt_dir: path to prompt directory
        cmp_dir: reference comparison directory
        eligible_vids: list of variant IDs to analyze
    """
    print(f"\n=== Analysis Phase ===")

    sv_by_id = {v["id"]: v for v in stage_variants}

    analysis_procs = {}

    for vid in eligible_vids:
        r = stage_results.get(vid, {})
        if r.get("eval1_exit_code") != 0:
            print(f"  variant{vid}: skipping analysis (eval did not pass)")
            continue

        session_id = r.get("session_id")
        if not session_id:
            print(f"  variant{vid}: skipping analysis (no session_id)")
            continue

        v = sv_by_id[vid]

        # Generate ANALYSIS.md
        analysis_md_content = generate_analysis_md(
            prompt_dir, config["design"], v["run_dir"], cmp_dir
        )
        analysis_md_path = os.path.join(v["dir"], "ANALYSIS.md")
        with open(analysis_md_path, "w") as f:
            f.write(analysis_md_content)

        prompt = generate_analysis_prompt()

        log_path = os.path.join(v["dir"], "analysis.log")

        analysis_start = datetime.now()
        proc, log_file = launch_analysis(
            v["dir"], prompt_dir, session_id, prompt, log_path
        )
        analysis_procs[vid] = {
            "proc": proc,
            "log_file": log_file,
            "start_time": analysis_start,
        }
        print(f"  variant{vid}: analysis PID {proc.pid}")

    if analysis_procs:
        print(f"\nWaiting for {len(analysis_procs)} analysis processes...")
        for vid, info in analysis_procs.items():
            ret = info["proc"].wait()
            analysis_end = datetime.now()
            info["log_file"].close()
            stage_results[vid]["analysis_exit_code"] = ret
            stage_results[vid]["analysis_start"] = info["start_time"].isoformat()
            stage_results[vid]["analysis_end"] = analysis_end.isoformat()
            stage_results[vid]["analysis_duration_s"] = (
                analysis_end - info["start_time"]
            ).total_seconds()
            status = "PASS" if ret == 0 else "FAIL"
            print(f"  variant{vid} analysis: {status}")


def run_reflection_phase(stage_variants, stage_results, parent_map, config,
                         prompt_dir, cmp_dir):
    """Run reflection on iter{X}.2 variants.

    For each variant:
    - Current Run Dir = this variant's run dir
    - Previous Run Dir = parent's run dir in iter{X}.1
    - Previous Suggestion = parent's analysis_suggestion.md
    - Reference Dir = cmp_dir

    Args:
        stage_variants: list of variant dicts for iter{X}.2
        stage_results: dict vid -> result dict (mutated)
        parent_map: dict vid -> parent info
        config: parsed config dict
        prompt_dir: path to prompt directory
        cmp_dir: reference comparison directory
    """
    print(f"\n=== Reflection Phase ===")

    sv_by_id = {v["id"]: v for v in stage_variants}

    reflection_procs = {}

    for v in stage_variants:
        vid = v["id"]
        r = stage_results.get(vid, {})
        if r.get("eval1_exit_code") != 0:
            print(f"  variant{vid}: skipping reflection (eval did not pass)")
            continue

        pinfo = parent_map[vid]
        prev_suggestion = pinfo["suggestion_path"]
        if not os.path.exists(prev_suggestion):
            print(f"  variant{vid}: skipping reflection (no parent suggestion)")
            continue

        # Generate REFLECTION.md
        reflection_md_content = generate_reflection_md(
            prompt_dir, config["design"],
            v["run_dir"],                 # current run dir
            pinfo["parent_run_dir"],      # previous run dir
            cmp_dir,
            prev_suggestion               # previous suggestion
        )
        reflection_md_path = os.path.join(v["dir"], "REFLECTION.md")
        with open(reflection_md_path, "w") as f:
            f.write(reflection_md_content)

        prompt = "Follow REFLECTION.md"
        log_path = os.path.join(v["dir"], "reflection.log")

        reflection_start = datetime.now()
        proc, lf = launch_claude_with_prompt(v["dir"], prompt_dir, log_path, prompt)
        reflection_procs[vid] = {
            "proc": proc,
            "log_file": lf,
            "start_time": reflection_start,
        }
        print(f"  variant{vid}: reflection PID {proc.pid}")

    if reflection_procs:
        print(f"\nWaiting for {len(reflection_procs)} reflection processes...")
        for vid, info in reflection_procs.items():
            ret = info["proc"].wait()
            reflection_end = datetime.now()
            info["log_file"].close()
            stage_results[vid]["reflection_exit_code"] = ret
            stage_results[vid]["reflection_start"] = info["start_time"].isoformat()
            stage_results[vid]["reflection_end"] = reflection_end.isoformat()
            stage_results[vid]["reflection_duration_s"] = (
                reflection_end - info["start_time"]
            ).total_seconds()
            status = "PASS" if ret == 0 else "FAIL"
            print(f"  variant{vid} reflection: {status}")


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def print_stage_summary(stage_name, stage_variants, stage_results, parent_map=None):
    """Print a summary table for a stage."""
    print(f"\n--- {stage_name} Summary ---")
    header = f"{'Variant':<10} {'Exit':<6} {'Eval':<6} {'WL':<14}"
    if parent_map:
        header += f" {'Parent':<10}"
    header += f" {'Run(min)':<10} {'Eval(min)':<10}"
    print(header)
    print("-" * len(header))

    for v in stage_variants:
        vid = v["id"]
        r = stage_results.get(vid, {})

        exit_code = r.get("exit_code", "-")
        exit_str = "PASS" if exit_code == 0 else ("FAIL" if exit_code else "-")

        eval_code = r.get("eval1_exit_code")
        eval_str = "PASS" if eval_code == 0 else ("FAIL" if eval_code is not None else "-")

        wl = parse_routed_wirelength(v["run_dir"])
        wl_str = f"{wl:.0f}" if wl != float('inf') else "-"

        run_min = r.get("run1_duration_s", 0) / 60.0
        eval_min = r.get("eval1_duration_s", 0) / 60.0

        line = f"variant{vid:<3} {exit_str:<6} {eval_str:<6} {wl_str:<14}"
        if parent_map:
            pvid = parent_map.get(vid, {}).get("parent_vid", "-")
            line += f" v{pvid:<9}"
        line += f" {run_min:<10.1f} {eval_min:<10.1f}"
        print(line)


def main():
    config = parse_args()
    n = config["n"]
    output_dir = config["output_dir"]
    prompt_dir = config["prompt_dir"]
    eval_script = config["eval_script"]
    cmp_dir = config.get("cmp_dir")
    iterations = config["iterations"]
    top_n = config["top_n"]
    replication = config["replication"]

    print(f"=== VLM-MP Parallel Run Orchestrator (Tournament Mode) ===")
    print(f"Design:        {config['design']}")
    print(f"Design Dir:    {config['design_dir']}")
    print(f"Output Dir:    {output_dir}")
    print(f"Eval Script:   {eval_script}")
    print(f"Prompt Dir:    {prompt_dir}")
    print(f"CMP Dir:       {cmp_dir or 'Not set (analysis will be skipped)'}")
    print(f"Variants:      {n}")
    print(f"Channel Width: {config['channel_width']}")
    print(f"Iterations:    {iterations}")
    print(f"Top N:         {top_n}")
    print(f"Replication:   {replication}")
    timeout_s = config.get("placement_timeout_s", 0)
    timeout_str = f"{timeout_s}s ({timeout_s/3600:.1f}h)" if timeout_s else "disabled"
    print(f"Placement TO:  {timeout_str}")
    print(f"Dry Run:       {config['dry_run']}")
    print()

    # Create output directory
    os.makedirs(output_dir, exist_ok=True)

    # Tee stdout/stderr to a log file
    log_file = open(os.path.join(output_dir, "run_parallel.log"), "w")
    sys.stdout = TeeStream(sys.stdout, log_file)
    sys.stderr = TeeStream(sys.stderr, log_file)
    atexit.register(log_file.close)

    if config["dry_run"]:
        print(f"[DRY RUN] Tournament flow with {iterations} iteration(s):\n")
        for iter_num in range(1, iterations + 1):
            print(f"  iter{iter_num}.1: {n} variants → placement → eval → rank(top {top_n}) → analysis")
            print(f"    Replication: top-1 gets {replication[0]} copies", end="")
            for i in range(1, len(replication)):
                print(f", top-{i+1} gets {replication[i]}", end="")
            print()
            if iter_num < iterations:
                print(f"  iter{iter_num}.2: {n} variants (replicated) → placement → eval → reflection")
            else:
                print(f"  iter{iter_num}.2: {n} variants (replicated) → placement → eval → STOP (last iter)")
            print()

        # Create directories for iter1.1 as preview
        stage_dir = os.path.join(output_dir, "iter1.1")
        variants = _create_stage_variants(stage_dir, n)
        for v in variants:
            main_md_content = generate_main_md(prompt_dir, config, v["run_dir"])
            main_md_path = os.path.join(v["dir"], "MAIN.md")
            with open(main_md_path, "w") as f:
                f.write(main_md_content)
            print(f"  Created {os.path.relpath(main_md_path, output_dir)}")

        print("\nReview generated MAIN.md files before running without --dry-run.")
        return

    # ==================================================================
    # Tournament iteration loop
    # ==================================================================
    # Track all stages for final summary
    all_stages = []  # list of (stage_name, variants, results, parent_map_or_None)

    prev_reflection_parent_map = None

    for iter_num in range(1, iterations + 1):
        # ---- iter{X}.1: Placement ----
        stage_x1_dir = os.path.join(output_dir, f"iter{iter_num}.1")

        if iter_num == 1:
            stage_x1_variants, stage_x1_results = run_initial_stage(
                stage_x1_dir, config, prompt_dir, eval_script
            )
        else:
            stage_x1_variants, stage_x1_results = run_initial_stage(
                stage_x1_dir, config, prompt_dir, eval_script,
                parent_map=prev_reflection_parent_map
            )

        all_stages.append((f"iter{iter_num}.1", stage_x1_variants, stage_x1_results, None))
        print_stage_summary(f"iter{iter_num}.1", stage_x1_variants, stage_x1_results)

        # ---- Rank and select top_n ----
        if not cmp_dir:
            print(f"\nNo cmp_dir set — skipping analysis/replication phases.")
            break

        ranked = rank_and_select(stage_x1_variants, stage_x1_results, top_n)
        if not ranked:
            print(f"\nNo variants with successful eval — stopping.")
            break

        # ---- Analysis on top_n only ----
        eligible_vids = [vid for vid, _wl in ranked]
        run_analysis_phase(
            stage_x1_variants, stage_x1_results, config, prompt_dir, cmp_dir,
            eligible_vids
        )

        # ---- Build replication map ----
        # Only use ranked variants that have successful analysis
        ranked_with_analysis = [
            (vid, wl) for vid, wl in ranked
            if stage_x1_results.get(vid, {}).get("analysis_exit_code") == 0
        ]
        if not ranked_with_analysis:
            print(f"\nNo variants with successful analysis — stopping.")
            break

        # Adjust replication whenever fewer survivors are available than
        # `replication` expects. This covers two failure modes:
        #   (a) some analysis runs failed (len(ranked_with_analysis) < len(ranked))
        #   (b) fewer than top_n variants passed eval to begin with
        #       (len(ranked) < top_n == len(replication))
        # Without this, build_replication_map produces a parent_map with
        # fewer than n entries and run_replicated_stage hits KeyError on
        # the missing variant id.
        num_parents = len(ranked_with_analysis)
        if num_parents < len(replication):
            base = n // num_parents
            remainder = n % num_parents
            adjusted_replication = [
                base + (1 if i < remainder else 0)
                for i in range(num_parents)
            ]
            print(
                f"\nNote: only {num_parents} parent(s) available "
                f"(replication expects {len(replication)}). "
                f"Redistributing: {adjusted_replication} (sum={sum(adjusted_replication)})."
            )
        else:
            adjusted_replication = replication

        parent_map = build_replication_map(
            ranked_with_analysis, adjusted_replication, stage_x1_variants
        )

        print(f"\n--- Replication Map ---")
        for new_vid, pinfo in sorted(parent_map.items()):
            print(f"  iter{iter_num}.2/variant{new_vid} ← iter{iter_num}.1/variant{pinfo['parent_vid']}")

        # ---- iter{X}.2: Replicated placement ----
        stage_x2_dir = os.path.join(output_dir, f"iter{iter_num}.2")
        stage_x2_variants, stage_x2_results = run_replicated_stage(
            stage_x2_dir, parent_map, config, prompt_dir, eval_script
        )

        all_stages.append((f"iter{iter_num}.2", stage_x2_variants, stage_x2_results, parent_map))
        print_stage_summary(f"iter{iter_num}.2", stage_x2_variants, stage_x2_results, parent_map)

        # ---- Reflection on iter{X}.2 (skip on last iteration) ----
        if iter_num < iterations:
            run_reflection_phase(
                stage_x2_variants, stage_x2_results, parent_map, config,
                prompt_dir, cmp_dir
            )

            # Build parent map for next iteration's .1 stage
            prev_reflection_parent_map = build_reflection_parent_map(
                stage_x2_variants, stage_x2_results
            )
        else:
            print(f"\nLast iteration — skipping reflection.")

    # ==================================================================
    # Cross-stage progression summary
    # ==================================================================
    print(f"\n{'='*60}")
    print(f"  TOURNAMENT SUMMARY")
    print(f"{'='*60}")

    for stage_name, stage_variants, stage_results, parent_map in all_stages:
        print_stage_summary(stage_name, stage_variants, stage_results, parent_map)

    # Best WL per stage
    print(f"\n--- Best WL Progression ---")
    for stage_name, stage_variants, stage_results, _pm in all_stages:
        best_wl = float('inf')
        best_vid = None
        for v in stage_variants:
            vid = v["id"]
            r = stage_results.get(vid, {})
            if r.get("eval1_exit_code") == 0:
                wl = parse_routed_wirelength(v["run_dir"])
                if wl < best_wl:
                    best_wl = wl
                    best_vid = vid
        wl_str = f"{best_wl:.0f}" if best_wl != float('inf') else "N/A"
        vid_str = f"variant{best_vid}" if best_vid else "none"
        print(f"  {stage_name}: best WL = {wl_str} ({vid_str})")

    # Write run summary JSON
    summary_path = os.path.join(output_dir, "run_summary.json")
    summary = {
        "design": config["design"],
        "design_dir": config["design_dir"],
        "output_dir": output_dir,
        "n": n,
        "channel_width": config["channel_width"],
        "iterations": iterations,
        "top_n": top_n,
        "replication": replication,
        "stages": {},
    }
    for stage_name, stage_variants, stage_results, parent_map in all_stages:
        stage_data = {
            "variants": {},
        }
        for v in stage_variants:
            vid = v["id"]
            r = stage_results.get(vid, {})
            vdata = dict(r)
            vdata["run_dir"] = v["run_dir"]
            wl = parse_routed_wirelength(v["run_dir"])
            vdata["routed_wl"] = wl if wl != float('inf') else None
            if parent_map and vid in parent_map:
                vdata["parent_vid"] = parent_map[vid]["parent_vid"]
            stage_data["variants"][vid] = vdata
        summary["stages"][stage_name] = stage_data

    with open(summary_path, "w") as f:
        json.dump(summary, f, indent=2)
    print(f"\nSummary written to {summary_path}")


if __name__ == "__main__":
    main()
