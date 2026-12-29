#!/usr/bin/env bash
set -euo pipefail

SRC_TV="$HOME/Downloads/_plex/tv"
SRC_MOV="$HOME/Downloads/_plex/movies"
DEST_BASE="/Volumes/_docker_configs/kometa/config/assets"

timestamp() { date +"%Y-%m-%d %H:%M:%S"; }
log() { echo "[$(timestamp)] $*"; }

for type in tv movies; do
  case $type in
    tv)    src="$SRC_TV" ;;
    movies) src="$SRC_MOV" ;;
  esac
  dest="$DEST_BASE/$type"

  [[ -d $src ]] || continue
  mkdir -p "$dest"

  non_webp_count=$(find "$src" -type f ! -iname "*.webp" | wc -l | tr -d "[:space:]")
  if [[ $non_webp_count -gt 0 ]]; then
    log "Leaving $non_webp_count non-WebP file(s) in place under $src"
  fi

  find "$src" -type f -iname "*.webp" -print0 |
  while IFS= read -r -d '' item; do
    relative_path="${item#$src/}"
    target="$dest/$relative_path"
    target_dir="$(dirname "$target")"

    mkdir -p "$target_dir"
    cp -f -X "$item" "$target"
    rm -f "$item"
  done
done

# remove only folders emptied by moving WebP files
for src in "$SRC_TV" "$SRC_MOV"; do
  [[ -d $src ]] || continue
  find "$src" -depth -type d -empty -delete
done

# remove top-level _plex if both are gone
[[ -d "${SRC_TV%/*}" ]] && rmdir "${SRC_TV%/*}" 2>/dev/null || true
