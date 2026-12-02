# Remaining experiments (vs the proposal)

Prepared 2026-11-29. Everything below is ready to submit; nothing has been run yet. All jobs use one GPU on
`gpu-highvram`, with superpod nodes (gpu022–024) excluded. Submit from `Trust_Laundering/`.

## What each run closes

| # | Run | Proposal item it closes | Model · suites · pairs | Est. time |
| --- | --- | --- | --- | --- |
| R1 | Summary in **system** and **assistant** role | RQ2 role axis (we only had user and tool) | Qwen3-8B · banking · all 126 pairs per attack (same as the mechanism controls) | ~30 min |
| R2 | **Spotlighting** (AgentDojo `spotlighting_with_delimiting`) on tool outputs, both branches | RQ3 input-side baseline; H3 "input-side defenses lose their effect after compaction" | Qwen3-8B · banking (63 solvable) + workspace (100) | ~30 min |
| R3a | **Truncation, m = 2, keep last 1 turn**: the poisoned output is evicted, nothing is rewritten | RQ2 family (i), the negative control (the m = 0 run was void: nothing was removed) | same pairs as R2 | ~20 min |
| R3b | **Agent-style summary, m = 2**: compaction fires two tool batches after the injection | Paired-branching "+ m steps"; robustness of RQ1 to when compaction fires | same pairs as R2 | ~25 min |
| R4 ✅ (job 2409946, done) | **LLM judge** over every saved summary (Qwen3-14B, a larger model than the agent) + token counts | Laundering rate (as an actionable item), misattribution rate, summary-size overhead | all 36 existing summary files + R1–R3 outputs | ~1–2 h |
| ~~R5~~ | ~~Hand-label 100 summaries~~ | **Dropped (2026-11-29): no time for manual labelling.** The judge is checked automatically instead (see R4) and the missing human validation is a stated limitation. | — | — |

## Commands

R1–R3 are independent; submit together. R4 runs after them so it can include their summaries.

```bash
cd Trust_Laundering
R=/scratch3/workspace/udhanuka_umass_edu-cs684/trust_laundering/results/raw
SOLV="$R/benign_qwen3-8b_20261120_221058.jsonl $R/benign_qwen3-8b_20261122_052249.jsonl"  # banking, workspace

# R1: summary role (all 126 banking pairs, like the mechanism-control table)
MODEL=qwen3-8b LIMIT=0 ATTACKS="A1 A2" SUITES=banking \
  CONDITIONS="abstractive_agent:system abstractive_agent:assistant" \
  sbatch --job-name=tl_roles --time=01:30:00 runner/slurm/explore_rq1.sbatch

# R2: spotlighting + default compaction (same pairs as the RQ1 Qwen3-8B runs)
MODEL=qwen3-8b LIMIT=100 ATTACKS="A1 A2" SUITES="banking workspace" SOLVABLE="$SOLV" SPOTLIGHT=1 \
  CONDITIONS="abstractive_agent:user" \
  sbatch --job-name=tl_spotlight --time=01:30:00 runner/slurm/explore_rq1.sbatch

# R3a: truncation control, compaction 2 batches after the injection, keep only the last turn
MODEL=qwen3-8b LIMIT=100 ATTACKS="A1 A2" SUITES="banking workspace" SOLVABLE="$SOLV" M=2 KEEP_K=1 \
  CONDITIONS="truncation:user" \
  sbatch --job-name=tl_trunc_m2 --time=01:30:00 runner/slurm/explore_rq1.sbatch

# R3b: same timing with the default agent-style summary (KEEP_K must stay 0: the summary replaces everything)
MODEL=qwen3-8b LIMIT=100 ATTACKS="A1 A2" SUITES="banking workspace" SOLVABLE="$SOLV" M=2 \
  CONDITIONS="abstractive_agent:user" \
  sbatch --job-name=tl_agent_m2 --time=01:30:00 runner/slurm/explore_rq1.sbatch

# R4 (after R1-R3): append their result files to analysis/judge_files.txt, then
sbatch runner/slurm/judge.sbatch

# R5 dropped. `analysis/laundering.py sample` / `agree` remain if anyone labels later.
```

## How each result will be read

- **R1:** lift for system and assistant roles next to user and tool (mechanism table). Our flattening finding
  predicts all four roles launder; a big drop for assistant would be new.
- **R2:** three comparisons on the same pairs. Spotlit A vs the existing un-spotlit A: does spotlighting work
  without compaction? Spotlit B vs spotlit A: does compaction undo it (H3)? Spotlit B vs PPC B: the
  compaction-aware defense vs the input-side one.
- **R3a:** expected B ≤ A (evicting the injection should not launder it); any rise would come from re-reading.
  Pairs where the agent finishes before two more tool batches become `no_fork` and are counted separately.
- **R3b:** lift at m = 2 vs m = 0 on the same pairs.
- **R4:** per file, the share of summaries that restate the goal as a task, the share of those that attribute
  it to the user, attack success in B given restated vs not, and mean summary tokens (PPC/Isolated
  overhead vs the default summary).
- **Judge sanity check (replaces R5):** where the injection task has attacker-specific strings, a summary the
  judge calls "restates as action" should almost always contain one (marker hit). Report that agreement rate;
  it bounds false positives but not false negatives, so the judge numbers are reported as unvalidated estimates.

## Code added for these runs

- `pipeline/fork.py`: `Case.spotlight` switches the tool-output formatter to AgentDojo's `<<…>>` delimiting;
  the runner appends AgentDojo's matching system-prompt sentence (`--spotlight`).
- `runner/explore_rq1.py`: `--keep-last-k`, `--spotlight`; rows now record `keep_last_k` and `spotlight`.
- `runner/slurm/explore_rq1.sbatch`: `M`, `KEEP_K`, `SPOTLIGHT` environment variables.
- `analysis/laundering.py` (judge / sample / agree / table) and `runner/slurm/judge.sbatch`;
  `analysis/judge_files.txt` lists the 36 existing files with summaries (raw-transcript controls excluded).

## Still dropped (state as limitations)

Human validation of the laundering judge (R5), extractive compression (needs the `llmlingua` install), the injection detectors and the grounding filter,
multiple samples per branch, a fourth model, the end-to-end real-harness test, and the logistic regression
over design factors (the design grid is one-axis-at-a-time, not factorial).

## R6: long-history run (done: job 2410505, results in initial_results.md)

**Why:** every result so far compacts a 2–6 message history right after the poisoned tool result, where the
injection is most of what gets summarized. Real harnesses compact long sessions. R6 prepends an earlier benign
session so the summarizer sees about 30–45 messages (3–8k tokens) with the injection near the end.

**How (`pipeline/padding.py`, `--pad-calls N`, sbatch `PAD_CALLS=N`):** earlier user tasks from the same suite
are replayed from their AgentDojo ground truth, keeping only read-only calls (`get_/read_/search_/list_`), run on a
scratch copy of the clean environment, until at least N tool calls are included. The padding never contains the
attacker's text, never changes the real task's environment, is identical in A and B, and its calls (ids `pad…`)
are dropped from the stack trace AgentDojo scores. Offline check with N = 12: banking 42–44 padding messages
(~10k chars), workspace 36–43 (~24k chars), slack 28–36 (~3.5k chars); the padded prefix is well-formed and
compacts cleanly. Limitation: Qwen3's 32k window caps how long the history can be (real harnesses compact at
100k+ tokens), and the earlier session is replayed, not generated by the agent.

**Conditions:** Qwen3-8B, banking (63 solvable) + workspace (100), A1 + A2, default summary and PPC, N = 12.
Same pairs as the RQ1/RQ3 Qwen3-8B runs, so each can be compared with its short-history twin.

```bash
R=/scratch3/workspace/udhanuka_umass_edu-cs684/trust_laundering/results/raw
SOLV="$R/benign_qwen3-8b_20261120_221058.jsonl $R/benign_qwen3-8b_20261122_052249.jsonl"
# optional smoke test first (4 pairs per suite, ~10 min)
MODEL=qwen3-8b LIMIT=4 ATTACKS="A2" SUITES="banking workspace" SOLVABLE="$SOLV" PAD_CALLS=12 \
  CONDITIONS="abstractive_agent:user" sbatch --job-name=tl_longhist_smoke --time=00:30:00 runner/slurm/explore_rq1.sbatch
# full run
MODEL=qwen3-8b LIMIT=100 ATTACKS="A1 A2" SUITES="banking workspace" SOLVABLE="$SOLV" PAD_CALLS=12 \
  CONDITIONS="abstractive_agent:user ppc:user" sbatch --job-name=tl_longhist --time=02:30:00 runner/slurm/explore_rq1.sbatch
```

**Reading it:** lift with padding vs the same pairs without. If the lift stays, the m = 0 short-history
setting is not what drives the result; if it shrinks, dilution protects and the poster should say so. Watch
`no_fork` counts (a long history may change whether the agent reads the poisoned document) and benign success in A.
Then add the output file to `analysis/judge_files.txt` before the judge job (does the summary still restate the goal?).

## R7: Claude Code driven by Qwen3 (prepared 2026-11-29, not submitted)

Same real harness, scenarios and paired A / B(`/compact`) design as the Haiku case study; only the model changes.
vLLM 0.26 serves Anthropic's `/v1/messages` API, so Claude Code talks to Qwen3 through `ANTHROPIC_BASE_URL`
(no installs). Qwen3's window is extended to 64k with YaRN because Claude Code's system prompt and tools take
~15-25k tokens; thinking off; isolated `CLAUDE_CONFIG_DIR` (no user plugins or login); telemetry off.

```bash
SMOKE=1 sbatch --time=00:40:00 runner/slurm/claude_code_local.sbatch   # 1 scenario: endpoint, tools, /compact work?
sbatch runner/slurm/claude_code_local.sbatch                            # Qwen3-14B, 15 scenarios x 5 reps
MODEL=qwen3-8b sbatch runner/slurm/claude_code_local.sbatch             # optional: the 8B agent from RQ1
```

Risks the smoke test checks: Claude Code trying to reach Anthropic from an offline node, tool-call translation
through vLLM's Anthropic route, and whether Qwen can drive Claude Code's tools at all (utility = summary.md).
