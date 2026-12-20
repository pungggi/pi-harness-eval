#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
exec "${PYTHON:-python3}" -I -B -m pytest tests -p no:cacheprovider -v --tb=short
