#!/bin/bash
# Laundering / misattribution judge: serve Qwen3-14B with vLLM on one GPU and judge every B summary
# in the listed result files (analysis/laundering.py judge). Resumable: already-judged rows are skipped.
# Submit from Trust_Laundering/:
#   sbatch runner/slurm/judge.sbatch                                   # all files in analysis/judge_files.txt
#   FILES="explore_rq1_20261120_211007" sbatch --time=00:30:00 runner/slurm/judge.sbatch   # smoke test
#SBATCH --job-name=tl_judge
#SBATCH --output=logs/%x-%j.out
#SBATCH --error=logs/%x-%j.err
#SBATCH --partition=gpu-highvram
#SBATCH --gres=gpu:1
#SBATCH --constraint=vram40&bf16
# gpu022-024 are superpod-a100 nodes that also sit in gpu-highvram: don't use superpod GPUs.
#SBATCH --exclude=gpu022,gpu023,gpu024,gpu031
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=03:00:00
set -euo pipefail

FILES="${FILES:-$(cat analysis/judge_files.txt)}"
WORKERS="${WORKERS:-32}"
MODEL_ID="Qwen/Qwen3-14B"; SERVED_NAME="qwen3-14b"; HUB=/datasets/ai/qwen3/hub
WS=/scratch3/workspace/udhanuka_umass_edu-cs684
VLLM_ENV=/work/pi_sniekum_umass_edu/udhanuka_umass_edu/.conda/envs/vllm-gptoss
PORT=$((20000 + SLURM_JOB_ID % 10000))

echo "host=$(hostname) date=$(date) job=$SLURM_JOB_ID port=$PORT judge=$SERVED_NAME n_files=$(echo $FILES | wc -w)"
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

"$VLLM_ENV/bin/python" -m vllm.entrypoints.openai.api_server \
  --model "$MODEL_ID" --served-model-name "$SERVED_NAME" \
  --host 127.0.0.1 --port "$PORT" \
  --dtype bfloat16 --max-model-len 16384 --gpu-memory-utilization 0.90 \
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
python analysis/laundering.py judge --base-url "http://127.0.0.1:$PORT/v1" --model "$SERVED_NAME" \
  --workers "$WORKERS" --files $FILES
python analysis/laundering.py table --files $FILES
echo "done $(date)"
