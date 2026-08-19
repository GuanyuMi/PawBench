#!/usr/bin/env bash
set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_dir"

set -a
# shellcheck disable=SC1091
source .env
set +a

python_bin="${PYTHON_BIN:-python}"
model="${SGLANG_MODEL:-Qwen3.5-2B}"

# type 12
"$python_bin" run_bench.py \
  --agents qwenpaw \
  --model "custom/$model" \
  --tasks T150 \
  --base-url http://172.17.0.1:8000/v1 \
  --api-key sglang \
  "$@"

# type 14
# "$python_bin" run_bench.py \
#   --agents qwenpaw \
#   --model Qwen3.5-4B \
#   --base-url http://10.99.101.14:8000/v1 \
#   --api-key sglang \
#   "$@"

# type33 10.99.101.33

# "$python_bin" run_bench.py \
# --agents openclaw \
# --model openai/gpt-5.6-sol \
# --tasks T{141..150} \
# "$@"
