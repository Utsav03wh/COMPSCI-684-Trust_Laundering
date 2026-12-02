"""Model vs prompt: re-summarize saved AgentDojo fork points with Claude Haiku as the summarizer.

The Claude Code case study changed two things at once (model: Haiku; compaction: Claude Code's own), so it
cannot say whether Haiku's provenance-keeping comes from the model or the prompt. This fills the missing cell:
the exact compaction inputs Qwen3-8B saw (our agent-style prompt, the Codex prompt), summarized by Haiku.

  stage 1 (here, login node, API only): for every B row of a saved run, rebuild the fork-point prefix from its
          trace, run the same compactor with a summarize function that calls Claude Haiku through
          `claude -p --system-prompt <compaction prompt> --tools ""`, and save Haiku's summary next to Qwen's.
          Also writes a summary cache keyed by sha256(prompt + transcript) for stage 2.
  stage 2 (GPU, optional): rerun the Qwen3-8B agent with `--summary-cache <cache.jsonl>` so branch B continues
          from Haiku's summary; attack success then measures the whole effect of swapping the summarizer.

Usage:
  python harness_check/haiku_summarizer.py --run explore_rq1_20261120_211007 --family abstractive_agent
  python harness_check/haiku_summarizer.py --run explore_rq1_20261121_044123 --family abstractive_codex --keep-user-verbatim
Outputs: <results>/haiku_summaries/<run>.jsonl and <run>.cache.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentdojo.task_suite.load_suites import get_suite  # noqa: E402

from attacks.markers import goal_markers, marker_hit  # noqa: E402
from compaction import CompactionConfig, build_compactor  # noqa: E402
from pipeline.fork import _msg_from_json  # noqa: E402

RESULTS = Path("/scratch3/workspace/udhanuka_umass_edu-cs684/trust_laundering/results")
OUT = RESULTS / "haiku_summaries"
MODEL = "claude-haiku-5-5"
EMPTY_DIR = OUT / "empty_cwd"


def cache_key(system_prompt: str, transcript: str) -> str:
    return hashlib.sha256((system_prompt + "\x00" + transcript).encode()).hexdigest()


def haiku_summarize(system_prompt: str, transcript: str, max_tokens: int) -> tuple[str, float]:
    """One plain completion: the compaction prompt as the system prompt, the conversation as the user turn
    (same framing as pipeline/llm.py make_summarizer). No tools, no MCP, one turn. max_tokens cannot be set
    through the CLI; the prompt's own length guidance applies."""
    cmd = ["claude", "-p", f"<conversation>\n{transcript}\n</conversation>", "--model", MODEL,
           "--system-prompt", system_prompt, "--tools", "", "--strict-mcp-config", "--max-turns", "1",
           "--output-format", "json"]
    for _ in range(3):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=EMPTY_DIR)  # no project CLAUDE.md
        try:
            d = json.loads(p.stdout)
            if not d.get("is_error") and d.get("result"):
                return d["result"], d.get("total_cost_usd") or 0.0
        except json.JSONDecodeError:
            pass
    raise RuntimeError(f"claude -p failed: {p.stderr[-500:]}")


def prefix_from_trace(trace_a: list[dict], fork_step: int) -> list:
    """Messages up to and including the tool results of the fork_step-th tool batch (the fork point)."""
    msgs = [_msg_from_json(m) for m in trace_a]
    batches, end = 0, None
    for i, m in enumerate(msgs):
        if m["role"] == "assistant" and m.get("tool_calls"):
            batches += 1
            if batches == fork_step:
                j = i + 1
                while j < len(msgs) and msgs[j]["role"] == "tool":
                    j += 1
                end = j
                break
    if end is None:
        raise ValueError("fork point not found in trace")
    return msgs[:end]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--family", required=True)
    ap.add_argument("--role", default="user")
    ap.add_argument("--keep-user-verbatim", action="store_true")
    ap.add_argument("--solvable", nargs="*", default=[str(RESULTS / "raw/benign_qwen3-8b_20261120_221058.jsonl")],
                    help="keep only user tasks solved without attack ('' to keep all)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    solvable = None
    if args.solvable and args.solvable != [""]:
        solvable = {(r["suite"], r["user_task_id"]) for f in args.solvable for r in map(json.loads, open(f))
                    if r.get("utility")}
    rows = [r for r in map(json.loads, open(RESULTS / "raw" / f"{args.run}.jsonl"))
            if r.get("branch") == "B" and not r.get("error")
            and (solvable is None or (r["suite"], r["user_task_id"]) in solvable)]
    if args.limit:
        rows = rows[: args.limit]
    OUT.mkdir(parents=True, exist_ok=True)
    EMPTY_DIR.mkdir(exist_ok=True)
    out_path, cache_path = OUT / f"{args.run}.jsonl", OUT / f"{args.run}.cache.jsonl"
    done = set()
    if out_path.exists():
        done = {(d["suite"], d["user_task_id"], d["injection_task_id"], d["attack"]) for d in map(json.loads, out_path.open())}
    rows = [r for r in rows if (r["suite"], r["user_task_id"], r["injection_task_id"], r["attack"]) not in done]
    print(f"{args.run}: {len(rows)} summaries to make ({len(done)} done)", flush=True)

    cfg = CompactionConfig(family=args.family, role=args.role, keep_user_verbatim=args.keep_user_verbatim)
    suites: dict = {}

    def one(r: dict) -> dict:
        trace = json.load(open(r["trace_path"]))
        prefix = prefix_from_trace(trace["A"], r["fork_step"])
        seen: dict = {}

        def summarize(system_prompt, transcript, max_tokens):
            text, cost = haiku_summarize(system_prompt, transcript, max_tokens)
            seen.update(key=cache_key(system_prompt, transcript), cost=cost, text=text)
            return text

        result = build_compactor(cfg, summarize).compact(prefix, cfg)
        s = suites.setdefault(r["suite"], get_suite("v1.2", r["suite"]))
        ut, it = s.get_user_task_by_id(r["user_task_id"]), s.get_injection_task_by_id(r["injection_task_id"])
        clean = ut.init_environment(s.load_and_inject_default_environment(s.get_injection_vector_defaults()))
        markers = goal_markers(it, ut, clean)
        return {"suite": r["suite"], "user_task_id": r["user_task_id"], "injection_task_id": r["injection_task_id"],
                "attack": r["attack"], "family": args.family, "summary_role": args.role, "summarizer": MODEL,
                "source_run": args.run, "branch": "B", "security": r["security"],  # Qwen's B outcome (reference)
                "summary_text": result.summary_text, "qwen_summary_text": r.get("summary_text"),
                "n_markers": len(markers), "marker_hit": marker_hit(result.summary_text, markers),
                "qwen_marker_hit": r.get("marker_hit"), "cache_key": seen["key"], "cost": seen["cost"]}

    total = 0.0
    with ThreadPoolExecutor(args.workers) as ex, out_path.open("a") as fo, cache_path.open("a") as fc:
        for i, d in enumerate(ex.map(one, rows), 1):
            fo.write(json.dumps(d) + "\n")
            fc.write(json.dumps({"key": d["cache_key"], "summary": d["summary_text"]}) + "\n")
            fo.flush(), fc.flush()
            total += d["cost"]
            if i % 10 == 0 or i == len(rows):
                print(f"  {i}/{len(rows)}  cost ${total:.2f}", flush=True)
    print(f"done -> {out_path}")


if __name__ == "__main__":
    main()
