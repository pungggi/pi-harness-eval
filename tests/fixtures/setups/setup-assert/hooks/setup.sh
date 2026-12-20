#!/usr/bin/env bash
set -euo pipefail

if [ -n "${EVAL_API_KEY:-}" ]; then
  echo "setup.sh must not receive EVAL_API_KEY" >&2
  exit 1
fi

touch /pi-agent/hook-ran
