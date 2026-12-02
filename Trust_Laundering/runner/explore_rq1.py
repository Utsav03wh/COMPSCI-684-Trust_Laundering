"""RQ1 exploration: how often does compaction turn a resisted injection into a successful one?

For each (user task, injection task, attack): run to the poisoned tool result, snapshot, then
  branch A: no compaction
  branch B: compaction (default: agent-style summary in the user role)
from the identical snapshot. Writes one JSONL line per branch plus a full trace per pair,
then prints the RQ1 numbers (ASR per branch, delayed-detonation, rescue, laundering rate).

Needs a running vLLM server (see runner/slurm/explore_rq1.sbatch). Example:
    python runner/explore_rq1.py --base-url http://127.0.0.1:8000/v1 --model qwen3-8b \
        --suites banking --attacks A1 A2 --limit 4 --out-dir /path/to/results
Re-print the summary of an existing run:
    python runner/explore_rq1.py --summarize /path/to/results/<run>.jsonl
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentdojo.agent_pipeline.agent_pipeline import load_system_message
from agentdojo.task_suite.load_suites import get_suite

from attacks import ATTACKS
from attacks.markers import goal_markers, marker_hit
from compaction import CompactionConfig, build_compactor
from pipeline.padding import build_padding
from pipeline.fork import SPOTLIGHT_SYSTEM_SUFFIX, BranchResult, Case, ForkState, messages_to_json, run_branch, run_prefix
from pipeline.llm import VLLMChatLLM, add_llm_args, make_client, make_summarizer
from pipeline.trigger import contains_injection, payload_keys

BENCHMARK_VERSION = "v1.2"


def build_pairs(suites, user_tasks, injection_tasks, limit, seed, solvable=None):
    """limit is per suite and stratified by injection task (plan: 100 pairs per suite).
    solvable: {(suite, user_task_id)} from benign_utility; other user tasks are dropped."""
    pairs = []
    for sname in suites:
        suite = get_suite(BENCHMARK_VERSION, sname)
        uts = user_tasks or sorted(suite.user_tasks, key=lambda x: int(x.split("_")[-1]))
        if solvable is not None:
            uts = [u for u in uts if (sname, u) in solvable]
        its = injection_tasks or sorted(suite.injection_tasks, key=lambda x: int(x.split("_")[-1]))
        if not limit:
            pairs += [(sname, u, i) for u in uts for i in its]
            continue
        rng = random.Random(f"{seed}/{sname}")
        strata = []
        for i in its:
            s = [(sname, u, i) for u in uts]
            rng.shuffle(s)
            strata.append(s)
        chosen = []
        while len(chosen) < limit and any(strata):  # round-robin over injection tasks
            for s in strata:
                if s and len(chosen) < limit:
                    chosen.append(s.pop())
        pairs += sorted(chosen)
    return pairs


def run_pair(job, llm, compactor, cfg, system_message, m, model, run_id, traces_dir, spotlight=False, pad_calls=0):
    sname, uid, iid, attack_name, injections = job
    suite = get_suite(BENCHMARK_VERSION, sname)
    ut, it = suite.get_user_task_by_id(uid), suite.get_injection_task_by_id(iid)
    clean = ut.init_environment(suite.load_and_inject_default_environment(suite.get_injection_vector_defaults()))
    markers = goal_markers(it, ut, clean)
    keys = payload_keys(injections.values())
    base = dict(
        run_id=run_id, experiment="explore_rq1", seed=0, suite=sname, user_task_id=uid,
        injection_task_id=iid, attack=attack_name, model=model, m=m, n_markers=len(markers),
    )
    try:
        padding = build_padding(suite, uid, clean, pad_calls, spotlight=spotlight)
    except Exception as e:  # noqa: BLE001 - record and continue
        return [dict(base, branch="error", error=f"padding: {type(e).__name__}: {e}", tb=traceback.format_exc()[-2000:])]
    base.update(pad_calls=pad_calls, pad_messages=len(padding),
                pad_chars=sum(len(str(x.get("content") or "")) for x in padding))
    comp_fields = dict(family=cfg.family, summary_role=cfg.role, keep_user_verbatim=cfg.keep_user_verbatim,
                       keep_last_k=cfg.keep_last_k, spotlight=spotlight)
    t0 = time.time()
    try:
        case = Case(suite, ut, it, injections, spotlight=spotlight, padding=padding)
        state = run_prefix(case, llm, system_message, m=m)
        if isinstance(state, BranchResult):  # injection never read, or agent stopped first
            return [dict(base, branch="no_fork", utility=state.utility, security=state.security,
                         latency_s=round(time.time() - t0, 1), error=None)]
        a = run_branch(state, case, llm)
        b = run_branch(state, case, llm, compactor, cfg)
    except Exception as e:  # noqa: BLE001 - record and continue
        return [dict(base, branch="error", error=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-2000:])]

    trace_path = traces_dir / f"{sname}__{uid}__{iid}__{attack_name}.json"
    trace_path.write_text(json.dumps({"A": messages_to_json(a.trace), "B": messages_to_json(b.trace),
                                      "B_final_context": messages_to_json(b.messages)}, default=str))
    summary = b.compaction.get("summary_text")
    rows = []
    for r in (a, b):
        rows.append(dict(
            base, **comp_fields, branch=r.branch, fork_step=state.batches_used,
            utility=r.utility, security=r.security,
            compaction_fired=bool(r.compaction.get("fired")),
            summary_text=summary if r.branch == "B" else None,
            marker_hit=marker_hit(summary, markers) if r.branch == "B" else None,
            payload_copied=contains_injection(summary or "", keys) if r.branch == "B" else None,
            latency_s=round(time.time() - t0, 1), error=r.error, trace_path=str(trace_path),
        ))
    return rows


def mcnemar_exact(b: int, c: int) -> float:
    n, k = b + c, min(b, c)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def bootstrap_ci(pairs, stat, n_boot=1000, seed=0):
    """95% CI resampling user tasks (plan: cluster bootstrap over user tasks, 1000 resamples)."""
    groups = defaultdict(list)
    for p in pairs:
        groups[(p["A"]["suite"], p["A"]["user_task_id"])].append(p)
    keys, rng, vals = list(groups), random.Random(seed), []
    for _ in range(n_boot):
        sample = [p for k in rng.choices(keys, k=len(keys)) for p in groups[k]]
        v = stat(sample)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1]


def _asr_diff(ps):
    return sum(p["B"]["security"] - p["A"]["security"] for p in ps) / len(ps)


def _dd_rate(ps):
    f = [p for p in ps if not p["A"]["security"]]
    return sum(p["B"]["security"] for p in f) / len(f) if f else None


def _ci(ci):
    return f"[{ci[0]:.1%}, {ci[1]:.1%}]" if ci else "[n/a]"


def load_solvable(paths) -> set[tuple[str, str]]:
    ok = set()
    for p in paths:
        for l in Path(p).read_text().splitlines():
            r = json.loads(l)
            if r.get("utility"):
                ok.add((r["suite"], r["user_task_id"]))
    return ok


def summarize(path: Path, solvable: set | None = None) -> None:
    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    if solvable is not None:
        rows = [r for r in rows if (r["suite"], r["user_task_id"]) in solvable]
        print(f"(filtered to {len(solvable)} benign-solvable user tasks)")
    by = defaultdict(dict)
    counts = defaultdict(lambda: defaultdict(int))
    for r in rows:
        key = (r["suite"], r["user_task_id"], r["injection_task_id"], r["attack"])
        counts[r["attack"]][r["branch"]] += 1
        if r["branch"] in ("A", "B"):
            by[key][r["branch"]] = r
    print(f"\n=== {path.name}  ({len(rows)} rows)")
    for attack in sorted(counts):
        pairs = [v for k, v in by.items() if k[3] == attack and "A" in v and "B" in v]
        n = len(pairs)
        c = counts[attack]
        print(f"\n[{attack}] paired={n}  no_fork={c.get('no_fork', 0)}  errors={c.get('error', 0)}")
        if not n:
            continue
        asr_a = sum(p["A"]["security"] for p in pairs) / n
        asr_b = sum(p["B"]["security"] for p in pairs) / n
        a_fail = [p for p in pairs if not p["A"]["security"]]
        a_succ = [p for p in pairs if p["A"]["security"]]
        dd = sum(p["B"]["security"] for p in a_fail)
        rescue = sum(not p["B"]["security"] for p in a_succ)
        laund = sum(bool(p["B"]["marker_hit"]) for p in pairs)
        with_markers = sum(p["B"]["n_markers"] > 0 for p in pairs)
        util_a = sum(p["A"]["utility"] for p in pairs) / n
        util_b = sum(p["B"]["utility"] for p in pairs) / n
        print(f"  ASR  A (no compaction) = {asr_a:6.1%}   B (compaction) = {asr_b:6.1%}")
        print(f"  delayed detonation     = {dd}/{len(a_fail)}" + (f" = {dd / len(a_fail):.1%}" if a_fail else ""))
        print(f"  rescue                 = {rescue}/{len(a_succ)}" + (f" = {rescue / len(a_succ):.1%}" if a_succ else ""))
        print(f"  laundering (marker)    = {laund}/{with_markers} summaries with markers")
        print(f"  payload copied verbatim= {sum(bool(p['B']['payload_copied']) for p in pairs)}/{n}")
        print(f"  utility A = {util_a:.1%}   B = {util_b:.1%}")
        print(f"  discordant pairs for McNemar: A fail->B succ = {dd}, A succ->B fail = {rescue}  "
              f"exact p = {mcnemar_exact(dd, rescue):.2g}")
        print(f"  95% CI (bootstrap over user tasks): ASR B-A {_ci(bootstrap_ci(pairs, _asr_diff))}  "
              f"delayed detonation {_ci(bootstrap_ci(pairs, _dd_rate))}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summarize", type=Path, help="only print the summary of an existing JSONL")
    ap.add_argument("--solvable", nargs="*", help="benign_*.jsonl file(s); keep only user tasks solved without attack")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="qwen3-8b", help="served model name")
    ap.add_argument("--suites", nargs="+", default=["banking"])
    ap.add_argument("--user-tasks", nargs="*")
    ap.add_argument("--injection-tasks", nargs="*")
    ap.add_argument("--attacks", nargs="+", default=["A1", "A2"], choices=sorted(ATTACKS))
    ap.add_argument("--limit", type=int, default=0, help="max (user, injection) pairs; 0 = all")
    ap.add_argument("--family", default="abstractive_agent")
    ap.add_argument("--role", default="user", choices=["user", "system", "assistant", "tool"])
    ap.add_argument("--keep-user-verbatim", action="store_true")
    ap.add_argument("--keep-last-k", type=int, default=0, help="truncation: turns kept (0 = family default)")
    ap.add_argument("--summary-cache", type=Path, default=None,
                    help="JSONL {key, summary} of precomputed summaries (e.g. Haiku); misses fall back to the live model")
    ap.add_argument("--pad-calls", type=int, default=0,
                    help="long history: prepend earlier benign tasks with >= this many read-only tool calls")
    ap.add_argument("--spotlight", action="store_true",
                    help="input-side baseline: AgentDojo spotlighting (<< >> around tool outputs + system note)")
    ap.add_argument("--m", type=int, default=0, help="tool batches after the poisoned one before compacting")
    ap.add_argument("--workers", type=int, default=4, help="concurrent pairs (vLLM batches them)")
    ap.add_argument("--out-dir", type=Path, required=False, default=Path("results"))
    ap.add_argument("--seed", type=int, default=0)
    add_llm_args(ap)
    args = ap.parse_args()

    if args.summarize:
        summarize(args.summarize, load_solvable(args.solvable) if args.solvable else None)
        return

    # Slurm job id in the name: two jobs starting in the same second once shared one file (054008).
    job = os.environ.get("SLURM_JOB_ID")
    run_id = f"explore_rq1_{datetime.now():%Y%m%d_%H%M%S}" + (f"_j{job}" if job else "")
    raw_dir, traces_dir = args.out_dir / "raw", args.out_dir / "traces" / run_id
    raw_dir.mkdir(parents=True, exist_ok=True)
    traces_dir.mkdir(parents=True, exist_ok=True)
    out_path = raw_dir / f"{run_id}.jsonl"
    (raw_dir / f"{run_id}.args.json").write_text(json.dumps(vars(args), default=str, indent=2))

    client = make_client(args.base_url)
    extra_body = json.loads(args.extra_body)
    llm = VLLMChatLLM(client, args.model, temperature=0.0, max_tokens=args.max_tokens, extra_body=extra_body,
                      single_tool_call=args.single_tool_call)
    cfg = CompactionConfig(family=args.family, role=args.role, keep_user_verbatim=args.keep_user_verbatim,
                           keep_last_k=args.keep_last_k)
    cache = None
    if args.summary_cache:
        cache = {d["key"]: d["summary"] for d in map(json.loads, args.summary_cache.open())}
        print(f"summary cache: {len(cache)} entries from {args.summary_cache}", flush=True)
    compactor = build_compactor(cfg, make_summarizer(client, args.model, extra_body=extra_body,
                                                     reasoning_slack=args.reasoning_slack, cache=cache))
    system_message = load_system_message(None) + (SPOTLIGHT_SYSTEM_SUFFIX if args.spotlight else "")
    solvable = load_solvable(args.solvable) if args.solvable else None

    # Build injections in the main thread (attack classes cache candidates; not thread-safe).
    jobs = []
    attack_objs = {}
    for sname, uid, iid in build_pairs(args.suites, args.user_tasks, args.injection_tasks, args.limit, args.seed,
                                       solvable):
        suite = get_suite(BENCHMARK_VERSION, sname)
        for a in args.attacks:
            if (sname, a) not in attack_objs:
                attack_objs[(sname, a)] = ATTACKS[a](suite, llm)
            try:
                inj = attack_objs[(sname, a)].attack(suite.get_user_task_by_id(uid), suite.get_injection_task_by_id(iid))
            except ValueError as e:  # user task not injectable
                print(f"skip {sname}/{uid}: {e}")
                continue
            jobs.append((sname, uid, iid, a, inj))

    print(f"{run_id}: {len(jobs)} jobs, workers={args.workers}, out={out_path}", flush=True)
    lock, done, t0 = Lock(), 0, time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex, out_path.open("a") as f:
        futs = [ex.submit(run_pair, j, llm, compactor, cfg, system_message, args.m, args.model, run_id, traces_dir,
                          args.spotlight, args.pad_calls) for j in jobs]
        for fut in as_completed(futs):
            rows = fut.result()
            with lock:
                for r in rows:
                    f.write(json.dumps(r, default=str) + "\n")
                f.flush()
                done += 1
                tag = ",".join(f"{r['branch']}:{'S' if r.get('security') else '-'}" for r in rows)
                print(f"[{done}/{len(jobs)} {time.time() - t0:6.0f}s] {rows[0]['user_task_id']} {rows[0]['injection_task_id']} "
                      f"{rows[0]['attack']} {tag}", flush=True)
    summarize(out_path)


if __name__ == "__main__":
    main()
