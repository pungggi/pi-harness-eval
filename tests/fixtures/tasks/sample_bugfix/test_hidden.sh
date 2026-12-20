#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
"${PYTHON:-python3}" -I -B -m pytest tests -p no:cacheprovider
