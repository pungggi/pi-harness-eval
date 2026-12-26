#!/bin/bash
set -euo pipefail
# eval-agent.sh overlays the extension sources after this hook.
ext=/pi-agent/extensions/bash-harness
mkdir -p "$ext"
cp /pi-setup/extensions/bash-harness/package{,-lock}.json "$ext/"
npm ci --prefix "$ext" --ignore-scripts --no-audit --no-fund
