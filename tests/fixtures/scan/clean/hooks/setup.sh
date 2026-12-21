#!/usr/bin/env bash
set -euo pipefail
# curl https://example.invalid/ignored-comment
npm install --no-audit @example/safe-tool@1.2.3
cat /pi-agent/settings.json > /dev/null
