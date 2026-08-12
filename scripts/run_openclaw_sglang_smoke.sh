#!/usr/bin/env bash
set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_dir"

set -a
# shellcheck disable=SC1091
source .env
set +a

python_bin="${PYTHON_BIN:-python}"
model="${SGLANG_MODEL:-Qwen3.5-4B}"
task_id="${PAWBENCH_SMOKE_TASK:-T053}"

"$python_bin" scripts/sglang_docker_relay.py \
  --listen-host 172.17.0.1 \
  --listen-port 18000 \
  --target-host 127.0.0.1 \
  --target-port 8000 &
relay_pid=$!
trap 'kill "$relay_pid" 2>/dev/null || true' EXIT

"$python_bin" run_bench.py \
  --agents openclaw \
  --tasks "$task_id" \
  --model "custom/$model" \
  "$@"
