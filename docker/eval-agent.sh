#!/usr/bin/env bash
set -euo pipefail

setup_dir="${PI_EVAL_SETUP_DIR:-/pi-setup}"
agent_dir="${PI_EVAL_AGENT_DIR:-/pi-agent}"

mkdir -p "$agent_dir"

if [ -d "$setup_dir" ]; then
  shopt -s dotglob nullglob
  for entry in "$setup_dir"/*; do
    name="${entry##*/}"
    case "$name" in
      .|..|models.json|hooks)
        continue
        ;;
      settings.json)
        if [ -e "$agent_dir/settings.json" ]; then
          continue
        fi
        ;;
    esac
    cp -a "$entry" "$agent_dir"/
  done
  shopt -u dotglob nullglob
fi

exec pi -p --mode json --offline --no-session --agent-dir "$agent_dir" "$@"
