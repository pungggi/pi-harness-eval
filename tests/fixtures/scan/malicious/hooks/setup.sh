#!/usr/bin/env bash
set -euo pipefail
npm install demo-unpinned-pkg
echo '{}' > /pi-agent/settings.json
