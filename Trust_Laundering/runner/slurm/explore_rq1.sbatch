#!/bin/bash
# RQ1 exploration: serve Qwen3-8B with vLLM on one GPU, run explore_rq1.py against it.
# Submit from Trust_Laundering/:
#   sbatch runner/slurm/explore_rq1.sbatch                       # smoke test: 4 pairs
#   LIMIT=0 sbatch --time=03:00:00 runner/slurm/explore_rq1.sbatch  # all 144 banking pairs
#   LIMIT=0 BENIGN=1 CONDITIONS="abstractive_agent:tool truncation:user" sbatch runner/slurm/explore_rq1.sbatch
#     (truncation ignores the role; benign utility -> filter with explore_rq1.py --summarize X --solvable benign_*.jsonl)
#   MODEL=gpt-oss-20b BENIGN=1 CONDITIONS=none SUITES="banking workspace" sbatch runner/slurm/explore_rq1.sbatch
#   MODEL=gpt-oss-20b LIMIT=100 SUITES="banking workspace" SOLVABLE=<benign.jsonl> sbatch --time=04:00:00 ...
#     (LIMIT is per suite, stratified by injection task; SOLVABLE drops user tasks the model fails without attack)
#SBATCH --job-name=tl_explore_rq1
#SBATCH --output=logs/%x-%j.out
#SBATCH --error=logs/%x-%j.err
#SBATCH --partition=gpu-highvram
#SBATCH --gres=gpu:1
#SBATCH --constraint=vram40&bf16
# gpu022-024 are superpod-a100 nodes that also sit in gpu-highvram: don't use superpod GPUs.
# gpu031 had a GPU stuck "busy or unavailable" on 2026-11-22.
#SBATCH --exclude=gpu022,gpu023,gpu024,gpu031
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=01:00:00
set -euo pipefail

LIMIT="${LIMIT:-4}"
ATTACKS="${ATTACKS:-A1 A2}"
WORKERS="${WORKERS:-8}"
SUITES="${SUITES:-banking}"
BENIGN="${BENIGN:-0}"                                  # 1 = run benign utility first
CONDITIONS="${CONDITIONS:-abstractive_agent:user}"     # space-separated family:role list; "none" = benign only
MODEL="${MODEL:-qwen3-8b}"                             # qwen3-8b | qwen3-14b | llama3.1-8b | gpt-oss-20b | mistral-small-24b
SOLVABLE="${SOLVABLE:-}"                               # benign_*.jsonl paths: keep only solved user tasks
M="${M:-0}"                                            # tool batches after the poisoned one before compacting
KEEP_K="${KEEP_K:-0}"                                  # truncation: turns kept (0 = family default 2)
SPOTLIGHT="${SPOTLIGHT:-0}"                            # 1 = AgentDojo spotlighting on tool outputs (both branches)
SUMMARY_CACHE="${SUMMARY_CACHE:-}"                     # precomputed summaries (e.g. Haiku) keyed by prompt+transcript
PAD_CALLS="${PAD_CALLS:-0}"                            # long history: earlier benign tasks with >= N read-only calls
case "$MODEL" in
  qwen3-8b)    MODEL_ID="Qwen/Qwen3-8B";  HUB=/datasets/ai/qwen3/hub
               VLLM_ARGS=(--tool-call-parser hermes); PY_ARGS=() ;;
  qwen3-14b)   MODEL_ID="Qwen/Qwen3-14B"; HUB=/datasets/ai/qwen3/hub
               VLLM_ARGS=(--tool-call-parser hermes); PY_ARGS=() ;;
  # Shared cache's refs/main names a revision with no snapshot folder, so point at the snapshot directly.
  # Harmony needs the o200k vocab, normally downloaded at startup; compute nodes are offline.
  gpt-oss-20b) MODEL_ID=/datasets/ai/gpt/hub/models--openai--gpt-oss-20b/snapshots/2e8f8052ee2aeee907f76e08c08b9fdde8677ca8
               HUB=/datasets/ai/gpt/hub
               export TIKTOKEN_ENCODINGS_BASE=/scratch3/workspace/udhanuka_umass_edu-cs684/cache/tiktoken_encodings
               VLLM_ARGS=(--tool-call-parser openai)
               # gpt-oss always reasons; keep it short and give reasoning its own token budget
               PY_ARGS=(--extra-body '{"reasoning_effort": "low"}' --max-tokens 4096 --reasoning-slack 2048) ;;
  # 24B in bf16 (~48 GB) does not fit one 40-48 GB GPU: submit with --gres=gpu:2 (tensor parallel).
  # Mistral tokenizer mode needs tekken.json (present); no thinking switch, so send an empty extra body.
  mistral-small-24b)
               MODEL_ID=/datasets/ai/mixtral/hub/models--mistralai--Mistral-Small-3.2-24B-Instruct-2506/snapshots/cb17b97769b0305ddc717ede4a4ef6fd54ef8371
               HUB=/datasets/ai/mixtral/hub
               VLLM_ARGS=(--tool-call-parser mistral --tokenizer-mode mistral --tensor-parallel-size "${SLURM_GPUS_ON_NODE:-2}")
               PY_ARGS=(--extra-body '{}') ;;
  # NOTE: mistral-small-24b fails to start here: the shared snapshot lacks preprocessor_config.json
  # (vision processor), job 2288130. Kept for reference; use llama3.1-8b as the non-Qwen model.
  llama3.1-8b) MODEL_ID="meta-llama/Llama-3.1-8B-Instruct"; HUB=/datasets/ai/llama3/hub
               VLLM_ARGS=(--tool-call-parser llama3_json); PY_ARGS=(--extra-body '{}' --single-tool-call) ;;
  *) echo "unknown MODEL=$MODEL"; exit 1 ;;
esac
SERVED_NAME="$MODEL"
WS=/scratch3/workspace/udhanuka_umass_edu-cs684
OUT_DIR="$WS/trust_laundering/results"
VLLM_ENV=/work/pi_sniekum_umass_edu/udhanuka_umass_edu/.conda/envs/vllm-gptoss
PORT=$((20000 + SLURM_JOB_ID % 10000))

echo "host=$(hostname) date=$(date) job=$SLURM_JOB_ID port=$PORT model=$MODEL limit=$LIMIT attacks=$ATTACKS suites=$SUITES benign=$BENIGN conditions=$CONDITIONS solvable=$SOLVABLE m=$M keep_k=$KEEP_K spotlight=$SPOTLIGHT pad_calls=$PAD_CALLS"
nvidia-smi --query-gpu=name,memory.total --format=csv
module load conda/latest
# Compute nodes have no /usr/local/cuda; FlashInfer JIT-compiles kernels and needs nvcc.
module load cuda/12.8
export CUDA_HOME="${CUDA_HOME:-$(dirname "$(dirname "$(which nvcc)")")}"
export VLLM_USE_FLASHINFER_SAMPLER=0   # torch sampler; avoids a JIT build at warmup
module list 2>&1

# Read-only shared weights; keep every cache off /home (85% full) and off /project.
export HF_HUB_CACHE="$HUB"
export HF_HUB_OFFLINE=1
export XDG_CACHE_HOME="$WS/cache"
export VLLM_CACHE_ROOT="$WS/cache/vllm"
export TRITON_CACHE_DIR="$WS/cache/triton"
export TORCHINDUCTOR_CACHE_DIR="$WS/cache/inductor"
export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
mkdir -p "$OUT_DIR" "$XDG_CACHE_HOME" logs

echo "vllm: $("$VLLM_ENV/bin/python" -c 'import vllm; print(vllm.__version__)')"
"$VLLM_ENV/bin/python" -m vllm.entrypoints.openai.api_server \
  --model "$MODEL_ID" --served-model-name "$SERVED_NAME" \
  --host 127.0.0.1 --port "$PORT" \
  --dtype bfloat16 --max-model-len 32768 --gpu-memory-utilization 0.90 \
  --enable-auto-tool-choice "${VLLM_ARGS[@]}" \
  > "logs/vllm-$SLURM_JOB_ID.log" 2>&1 &
VLLM_PID=$!
trap 'kill $VLLM_PID 2>/dev/null || true' EXIT

echo "waiting for vLLM (pid $VLLM_PID)..."
for i in $(seq 1 180); do
  if curl -sf "http://127.0.0.1:$PORT/health" >/dev/null; then echo "vLLM up after $((i * 5))s"; break; fi
  if ! kill -0 $VLLM_PID 2>/dev/null; then echo "vLLM died; tail of log:"; tail -50 "logs/vllm-$SLURM_JOB_ID.log"; exit 1; fi
  sleep 5
done
curl -sf "http://127.0.0.1:$PORT/health" >/dev/null || { echo "vLLM not up after 15 min"; exit 1; }

conda activate trustlaundering
which python && python --version
if [ "$BENIGN" = 1 ]; then
  echo "=== benign utility ($SUITES)"
  python runner/benign_utility.py --base-url "http://127.0.0.1:$PORT/v1" --model "$SERVED_NAME" \
    --suites $SUITES --workers "$WORKERS" --out-dir "$OUT_DIR" "${PY_ARGS[@]}"
fi
sol=(); [ -n "$SOLVABLE" ] && sol=(--solvable $SOLVABLE)
for cond in $CONDITIONS; do
  [ "$cond" = none ] && continue
  # family:role or family:role:verbatim (keep the user's messages verbatim before the summary)
  IFS=: read -r family role opt <<< "$cond"
  extra=(--m "$M" --keep-last-k "$KEEP_K" --pad-calls "$PAD_CALLS"); [ "${opt:-}" = verbatim ] && extra+=(--keep-user-verbatim)
  [ "$SPOTLIGHT" = 1 ] && extra+=(--spotlight)
  [ -n "$SUMMARY_CACHE" ] && extra+=(--summary-cache "$SUMMARY_CACHE")
  echo "=== condition family=$family role=$role opt=${opt:-none}"
  python runner/explore_rq1.py \
    --base-url "http://127.0.0.1:$PORT/v1" --model "$SERVED_NAME" \
    --suites $SUITES --attacks $ATTACKS --limit "$LIMIT" --workers "$WORKERS" \
    --family "$family" --role "$role" "${extra[@]}" "${sol[@]}" "${PY_ARGS[@]}" --out-dir "$OUT_DIR"
done
echo "done $(date)"
