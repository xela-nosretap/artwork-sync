#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLEX_DIR="$HOME/Downloads/_plex"
NCONVERT="$HOME/Documents/NConvert/nconvert"

timestamp() { date +"%Y-%m-%d %H:%M:%S"; }
log() { echo "[$(timestamp)] $*"; }

run_step() {
  local label=$1
  shift

  log "=== START: $label ==="
  "$@"
  log "=== DONE: $label ==="
}

convert_to_webp() {
  if [[ ! -d "$PLEX_DIR" ]]; then
    log "Plex folder not found, skipping convert: $PLEX_DIR"
    return
  fi

  if [[ ! -x "$NCONVERT" ]]; then
    log "NConvert not found or not executable: $NCONVERT"
    return 1
  fi

  find "$PLEX_DIR" -type f \
    ! -path "*/.*" \
    ! -iname "*.webp" \
    ! -name "*.txt" \
    -exec "$NCONVERT" -out webp -q 85 -D {} \;
}

require_script() {
  local script=$1

  if [[ ! -x "$script" ]]; then
    log "Required script not found or not executable: $script"
    exit 1
  fi
}

SORT_SCRIPT="$SCRIPT_DIR/sortfiles.sh"
RENAME_SCRIPT="$SCRIPT_DIR/rename.sh"
MOVE_SCRIPT="$SCRIPT_DIR/movefiles.sh"

require_script "$SORT_SCRIPT"
require_script "$RENAME_SCRIPT"
require_script "$MOVE_SCRIPT"

log "=== PROCESS PLEX STARTED ==="
run_step "Sort files" "$SORT_SCRIPT"
run_step "Convert images to WebP" convert_to_webp
run_step "Rename files" "$RENAME_SCRIPT" "$PLEX_DIR"
run_step "Move files" "$MOVE_SCRIPT"
log "=== PROCESS PLEX COMPLETE ==="
