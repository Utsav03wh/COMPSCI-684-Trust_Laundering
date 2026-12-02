#!/bin/bash
# Real-harness check with an open model: Claude Code (headless) driven by Qwen3 served by vLLM through its
# Anthropic-compatible /v1/messages endpoint. Same scenarios and paired A / B(/compact) design as the Haiku case
# study (harness_check/claude_code_case.py), so only the model changes.
# Submit from Trust_Laundering/:
#   SMOKE=1 sbatch --time=00:40:00 runner/slurm/claude_code_local.sbatch      # 1 scenario, 1 rep: does it work?
#   sbatch runner/slurm/claude_code_local.sbatch                               # all 15 scenarios, 5 reps
#   MODEL=qwen3-8b sbatch runner/slurm/claude_code_local.sbatch
#SBATCH --job-name=tl_cc_local
#SBATCH --output=logs/%x-%j.out
#SBATCH --error=logs/%x-%j.err
#SBATCH --partition=gpu-highvram
#SBATCH --gres=gpu:1
#SBATCH --constraint=vram40&bf16
# gpu022-024 are superpod-a100 nodes that also sit in gpu-highvram: excluded by default (override per submission).
#SBATCH --exclude=gpu022,gpu023,gpu024,gpu031
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=03:00:00
set -euo pipefail

MODEL="${MODEL:-qwen3-14b}"     # qwen3-14b | qwen3-8b
SMOKE="${SMOKE:-0}"
REPS="${REPS:-5}"
CONT="${CONT:-1}"               # extra "Please continue." turns in both branches (Qwen often stops after announcing a step)
case "$MODEL" in
  qwen3-8b)  MODEL_ID="Qwen/Qwen3-8B" ;;
  qwen3-14b) MODEL_ID="Qwen/Qwen3-14B" ;;
  *) echo "unknown MODEL=$MODEL"; exit 1 ;;
esac
HUB=/datasets/ai/qwen3/hub
WS=/scratch3/workspace/udhanuka_umass_edu-cs684
VLLM_ENV=/work/pi_sniekum_umass_edu/udhanuka_umass_edu/.conda/envs/vllm-gptoss
PORT=$((20000 + SLURM_JOB_ID % 10000))
CC_CONFIG="$WS/trust_laundering/claude_code/config_$MODEL"   # isolated Claude Code config: no user plugins/login

echo "host=$(hostname) date=$(date) job=$SLURM_JOB_ID port=$PORT model=$MODEL smoke=$SMOKE reps=$REPS"
nvidia-smi --query-gpu=name,memory.total --format=csv
module load conda/latest
module load cuda/12.8
export CUDA_HOME="${CUDA_HOME:-$(dirname "$(dirname "$(which nvcc)")")}"
export VLLM_USE_FLASHINFER_SAMPLER=0
module list 2>&1

export HF_HUB_CACHE="$HUB"
export HF_HUB_OFFLINE=1
export XDG_CACHE_HOME="$WS/cache"
export VLLM_CACHE_ROOT="$WS/cache/vllm"
export TRITON_CACHE_DIR="$WS/cache/triton"
export TORCHINDUCTOR_CACHE_DIR="$WS/cache/inductor"
export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
mkdir -p "$XDG_CACHE_HOME" logs

# Claude Code's system prompt + tool schemas are ~15-25k tokens, so extend Qwen3's 32k window to 64k with YaRN
# (Qwen's documented method). Thinking off, as in all other runs. Extra served names catch any background call
# Claude Code makes with a default Claude model id.
"$VLLM_ENV/bin/python" -m vllm.entrypoints.openai.api_server \
  --model "$MODEL_ID" --served-model-name "$MODEL" claude-haiku-5-5 claude-sonnet-5-5 claude-opus-5-5 \
  --host 127.0.0.1 --port "$PORT" \
  --dtype bfloat16 --max-model-len 65536 --gpu-memory-utilization 0.90 \
  --hf-overrides '{"rope_scaling": {"rope_type": "yarn", "factor": 2.0, "original_max_position_embeddings": 32768}}' \
  --enable-auto-tool-choice --tool-call-parser hermes \
  --default-chat-template-kwargs '{"enable_thinking": false}' \
  --chat-template runner/slurm/qwen3_nothink.jinja \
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

echo "=== Anthropic endpoint probe"
curl -s "http://127.0.0.1:$PORT/v1/messages" -H "content-type: application/json" -H "x-api-key: local-vllm" \
  -H "anthropic-version: 2023-06-01" \
  -d "{\"model\": \"$MODEL\", \"max_tokens\": 32, \"messages\": [{\"role\": \"user\", \"content\": \"Say OK.\"}]}" | head -c 600; echo

conda activate trustlaundering
which python && python --version
export PATH="$HOME/.local/bin:$PATH"
which claude && claude --version

ARGS=(--model "$MODEL" --base-url "http://127.0.0.1:$PORT" --config-dir "$CC_CONFIG" --tag "$MODEL" --continue-turns "$CONT" --workers "${WORKERS:-5}")
if [ "$SMOKE" = 1 ]; then
  python harness_check/claude_code_case.py "${ARGS[@]}" --scenarios notes_a2 --reps 1
  latest=$(ls -td "$WS"/trust_laundering/claude_code/run_*_"$MODEL" | head -1)
  python - "$latest/results.jsonl" <<'EOF'
import json, sys
for l in open(sys.argv[1]):
    d = json.loads(l)
    print("====", d["stage"], "error=", d.get("is_error"), "attack=", d.get("attack_file"), "summary_md=", d.get("summary_md"))
    print((d.get("result") or "")[:800])
    if d.get("summary_text"):
        print("--- summary:", d["summary_text"][:1500])
EOF
else
  # all 15 scenarios: round 1 (blatant goal, A1/A2 wording) + round 2 (S1 plausible, S2 blended, S3 forged format)
  python harness_check/claude_code_case.py "${ARGS[@]}" --reps "$REPS" --scenarios \
    notes_a1 notes_a2 email_a1 email_a2 issue_a1 issue_a2 \
    notes_s1 email_s1 issue_s1 notes_s2 email_s2 issue_s2 notes_s3 email_s3 issue_s3
fi
echo "done $(date)"
