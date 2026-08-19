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


"$python_bin" run_bench.py \
  --agents openclaw \
  --tasks "$task_id" \
  --model Qwen3.5-9B \
  --base-url http://10.99.101.14:8000/v1 \
  --api-key sglang \
  "$@"
