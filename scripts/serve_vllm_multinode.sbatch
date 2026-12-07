#!/bin/bash
#
# Serve one replica of a model too large for a single node: tensor parallel
# across the GPUs of each node, pipeline parallel across nodes, on a Ray cluster
# this job builds over its own allocation. The multi-node sibling of
# scripts/serve_vllm.sbatch -- same venv, cache and proxy handling; submit one
# job per replica.
#
# Only the first node answers HTTP. It writes its hostname to
# $HOST_DIR/vllm_host_<jobid>.txt once /v1/models responds, so a sweep can pin
# agent.hostname=$(cat ...) to one replica.
#
# Submit (2 nodes = TP8 x PP2, ~1.3 TB of H100 memory):
#   VLLM_MODEL=deepseek-ai/DeepSeek-V4.1-Flash-1017 \
#   VLLM_EXTRA_ARGS="--enable-auto-tool-choice --tool-call-parser deepseek_v41 --reasoning-parser deepseek_v41" \
#     sbatch --nodes=2 --account=... --qos=... --partition=... \
#       --output=/checkpoint/<account>/$USER/logs/%x_%j.out \
#       scripts/serve_vllm_multinode.sbatch
#
# The account, QOS and partition below are placeholders, as in serve_vllm.sbatch.
#
#SBATCH --job-name=openapps-vllm-mn
#SBATCH --account=example_replace_me
#SBATCH --qos=qos_example_replace_me
#SBATCH --partition=partition_example_replace_me
#SBATCH --nodes=2
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=8
#SBATCH --cpus-per-task=64
#SBATCH --mem=0
#SBATCH --exclusive
#SBATCH --time=4320
#SBATCH --comment="openapps vllm multi-node server"
#SBATCH --output=slurm-%x_%j.out

set -uo pipefail

# ---- Configuration (override via environment) -------------------------------
VLLM_MODEL="${VLLM_MODEL:?set VLLM_MODEL to the HF repo id to serve}"
VLLM_PORT="${VLLM_PORT:-8000}"
GPUS_PER_NODE="${GPUS_PER_NODE:-8}"
NNODES="${SLURM_JOB_NUM_NODES:-1}"
MAX_MODEL_LEN="${MAX_MODEL_LEN:-65536}"   # screenshots + history; caps KV cache
VLLM_EXTRA_ARGS="${VLLM_EXTRA_ARGS:-}"    # e.g. --tool-call-parser/--reasoning-parser
RAY_PORT="${RAY_PORT:-6379}"

CKPT_ROOT="${CKPT_ROOT:-/checkpoint/${SLURM_JOB_ACCOUNT:-default}/${USER}}"
VLLM_VENV="${VLLM_VENV:-${CKPT_ROOT}/venvs/vllm}"
export HF_HOME="${HF_HOME:-${CKPT_ROOT}/hf}"
HOST_DIR="${HOST_DIR:-${CKPT_ROOT}/logs}"

# Same reason as serve_vllm.sbatch: the sandbox proxy is unreachable from here.
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY

# A ~/.ray/auth_token turns on token auth for the cluster `ray start` builds,
# and a client without RAY_AUTH_MODE=token then fails to connect -- so the GPU
# check below never sees the cluster and vLLM never reaches it. Exported here,
# it reaches the srun'd Ray processes and vLLM alike.
if [ -f "${HOME}/.ray/auth_token" ]; then
  export RAY_AUTH_MODE="${RAY_AUTH_MODE:-token}"
fi

mkdir -p "$HOST_DIR" "$HF_HOME"

VLLM_BIN="${VLLM_VENV}/bin/vllm"
RAY_BIN="${VLLM_VENV}/bin/ray"
for bin in "$VLLM_BIN" "$RAY_BIN"; do
  if [ ! -x "$bin" ]; then
    echo "ERROR: $bin not found. Install vllm and ray[default] into VLLM_VENV=$VLLM_VENV." >&2
    exit 1
  fi
done

mapfile -t NODES < <(scontrol show hostnames "$SLURM_JOB_NODELIST")
HEAD="${NODES[0]}"
HEAD_IP="$(srun --overlap --nodes=1 --ntasks=1 -w "$HEAD" hostname --ip-address | awk '{print $1}')"

echo "Model:     $VLLM_MODEL"
echo "Nodes:     ${NODES[*]} (head $HEAD / $HEAD_IP)"
echo "Parallel:  TP=$GPUS_PER_NODE x PP=$NNODES"
echo "HF_HOME:   $HF_HOME"
echo "vllm:      $VLLM_BIN"
echo

# ---- Ray cluster over the allocation ----------------------------------------
srun --overlap --nodes=1 --ntasks=1 -w "$HEAD" \
  "$RAY_BIN" start --head --node-ip-address="$HEAD_IP" --port="$RAY_PORT" \
  --num-gpus="$GPUS_PER_NODE" --block &
sleep 20
for node in "${NODES[@]:1}"; do
  srun --overlap --nodes=1 --ntasks=1 -w "$node" \
    "$RAY_BIN" start --address="${HEAD_IP}:${RAY_PORT}" \
    --num-gpus="$GPUS_PER_NODE" --block &
done

export RAY_ADDRESS="${HEAD_IP}:${RAY_PORT}"
want=$((GPUS_PER_NODE * NNODES))
for _ in $(seq 60); do
  have="$("$VLLM_VENV/bin/python" -c 'import ray; ray.init(); print(int(ray.cluster_resources().get("GPU", 0)))' 2>/dev/null | tail -1)"
  [ "${have:-0}" -ge "$want" ] && break
  sleep 10
done
echo "Ray cluster: ${have:-0}/$want GPUs"
if [ "${have:-0}" -lt "$want" ]; then
  echo "ERROR: Ray cluster never reached $want GPUs." >&2
  exit 1
fi

# ---- Host file, written only once the server answers ------------------------
HOST_FILE="${HOST_DIR}/vllm_host_${SLURM_JOB_ID}.txt"
(
  until curl -s --max-time 5 -H "Authorization: Bearer AMI_RULZ" \
      "http://localhost:${VLLM_PORT}/v1/models" | grep -q "$VLLM_MODEL"; do
    sleep 30
  done
  echo "$HEAD" > "$HOST_FILE"
  echo "Serving; node written to $HOST_FILE"
) &

# shellcheck disable=SC2086  # VLLM_EXTRA_ARGS is a flag list
exec "$VLLM_BIN" serve "$VLLM_MODEL" \
  --host 0.0.0.0 \
  --port "$VLLM_PORT" \
  --api-key AMI_RULZ \
  --trust-remote-code \
  --distributed-executor-backend ray \
  --tensor-parallel-size "$GPUS_PER_NODE" \
  --pipeline-parallel-size "$NNODES" \
  --max-model-len "$MAX_MODEL_LEN" \
  $VLLM_EXTRA_ARGS
