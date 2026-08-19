#!/usr/bin/env bash
set -Eeuo pipefail

visualization_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${PYTHON_BIN:-python3}" "$visualization_dir/server.py" "$@"
