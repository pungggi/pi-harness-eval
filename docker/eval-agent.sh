#!/usr/bin/env bash
set -euo pipefail

setup_dir="${PI_EVAL_SETUP_DIR:-/pi-setup}"
agent_dir="${PI_EVAL_AGENT_DIR:-/pi-agent}"

mkdir -p "$agent_dir"

if [ -d "$setup_dir" ]; then
  setup_real="$(realpath -m -- "$setup_dir")"
  setup_real="${setup_real%/}"
  if [ -z "$setup_real" ]; then
    setup_real="/"
  fi
  while IFS= read -r -d '' link; do
    resolved="$(realpath -m -- "$link")"
    if [ "$setup_real" != "/" ] && [ "$resolved" != "$setup_real" ] && [[ "$resolved" != "$setup_real/"* ]]; then
      echo "Refusing symlink escaping setup directory: $link" >&2
      exit 1
    fi
  done < <(find "$setup_dir" -type l -print0)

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
