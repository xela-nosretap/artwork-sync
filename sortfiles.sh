#!/usr/bin/env bash
set -euo pipefail

MOVIE_SRC="$HOME/Downloads/_plex/_unprocessed_movies"
MOVIE_DST="$HOME/Downloads/_plex/movies"
TV_SRC="$HOME/Downloads/_plex/_unprocessed_tv"
TV_DST="$HOME/Downloads/_plex/tv"
SCRIPT_NAME="$(basename "$0")"

timestamp() { date +"%Y-%m-%d %H:%M:%S"; }
log() { echo "[$(timestamp)] $*"; }

move_unique() {
  local src=$1 dst_dir=$2
  local base name ext target n

  base="$(basename "$src")"
  if [[ "$base" == *.* ]]; then
    name="${base%.*}"
    ext=".${base##*.}"
  else
    name="$base"
    ext=""
  fi

  target="$dst_dir/$base"
  n=1
  while [[ -e "$target" ]]; do
    target="$dst_dir/${name}_$n${ext}"
    ((n++))
  done

  mv "$src" "$target"
  printf '%s\n' "$target"
}

sort_movies() {
  log "=== SORTING MOVIES ==="

  if [[ ! -d "$MOVIE_SRC" ]]; then
    log "Movie source folder not found: $MOVIE_SRC"
    return
  fi

  mkdir -p "$MOVIE_DST"

  log "=== PROCESSING MOVIE ARCHIVES ==="
  find "$MOVIE_SRC" -type f \( -iname "*.zip" -o -iname "*.rar" -o -iname "*.7z" \) | while IFS= read -r arc; do
    local foldername
    foldername="${arc%.*}"
    log "Processing archive: $(basename "$arc")"
    mkdir -p "$foldername"

    if 7zz x -o"$foldername" -y "$arc" >/dev/null; then
      rm -f "$arc"
      log "  extracted to $foldername"
    else
      log "  FAILED to extract: $arc"
    fi
  done

  log "=== MOVING MOVIE FILES ==="
  find "$MOVIE_SRC" -type f ! -name "$SCRIPT_NAME" | while IFS= read -r file; do
    local fname base clean folder dest dest_name

    fname="$(basename "$file")"
    if [[ "$fname" == *.txt ]]; then
      log "Skipping text file: $fname"
      continue
    fi

    base="$(basename "${file%.*}")"
    # These belong in the same folder as the poster
    base="${base% - Backdrop}"
    base="${base% - Logo}"
    base="${base% - Thumb}"
    clean="$(echo "$base" | sed -E 's/ *\[[0-9]{4}\] *$//;s/ *Collection *$//;s/^ *//;s/ *$//')"

    if [[ -z "$clean" ]]; then
      log "Skipping file with empty derived folder name: $fname"
      continue
    fi

    folder="$MOVIE_DST/$clean"
    mkdir -p "$folder"

    dest="$(move_unique "$file" "$folder")"
    dest_name="$(basename "$dest")"
    if [[ "$dest_name" == "$fname" ]]; then
      log "Moved movie file: $fname -> $folder"
    else
      log "Moved movie file with rename: $fname -> $dest_name"
    fi
  done

  log "=== CLEANING MOVIE SOURCE ==="
  find "$MOVIE_SRC" -name "source.txt" -delete
  # Info file that comes inside set archives
  find "$MOVIE_SRC" -mindepth 2 -type f \( -name "* Set.txt" -o -name "* Set #*.txt" \) -delete
  find "$MOVIE_SRC" -mindepth 1 -type d -empty -delete
  log "=== MOVIES DONE ==="
}

sort_set_archive() {
  local zip=$1
  local tmp f fname target moved=0 unmatched=0

  tmp="$(mktemp -d)"
  if ! unzip -q -o "$zip" -d "$tmp" -x '*.txt'; then
    log "  FAILED to extract, leaving zip in place: $zip"
    rm -rf "$tmp"
    return 0
  fi

  while IFS= read -r -d '' f; do
    fname="$(basename "$f")"
    if [[ $fname =~ ^(.+\ \([0-9]{4}\)) ]]; then
      target="$TV_DST/${BASH_REMATCH[1]}"
      mkdir -p "$target"
      mv -f "$f" "$target/$fname"
      moved=$((moved + 1))
    else
      log "  No title and year in filename: $fname"
      unmatched=$((unmatched + 1))
    fi
  done < <(find "$tmp" -type f -print0)

  rm -rf "$tmp"
  if [[ $moved -gt 0 && $unmatched -eq 0 ]]; then
    rm -f "$zip"
    log "Set archive done: $moved file(s)"
  else
    log "Set archive incomplete: $moved moved, $unmatched unmatched, leaving zip in place"
  fi
}

sort_tv() {
  log "=== SORTING TV ==="

  if [[ ! -d "$TV_SRC" ]]; then
    log "TV source folder not found: $TV_SRC"
    return
  fi

  mkdir -p "$TV_DST"

  log "=== SCANNING LOOSE TV IMAGES ==="
  find "$TV_SRC" -maxdepth 1 -type f \( \
    -iname "*.jpg" -o -iname "*.jpeg" -o \
    -iname "*.png" -o -iname "*.webp" \) | while IFS= read -r img; do

    local fname folder_name target moved
    fname="$(basename "$img")"
    log "Found file: $fname"

    if [[ $fname =~ ^(.+)\ \(([0-9]{4})\) ]]; then
      folder_name="${BASH_REMATCH[1]} (${BASH_REMATCH[2]})"
      log "  folderName derived: $folder_name"
      target="$TV_DST/$folder_name"
      mkdir -p "$target"
      moved="$(move_unique "$img" "$target")"
      log "  moved $fname -> $target/$(basename "$moved")"
    else
      log "  SKIPPED (did not match pattern with year)"
    fi
  done

  log "=== PROCESSING TV ZIP FILES ==="
  find "$TV_SRC" -maxdepth 1 -type f -iname "*.zip" | while IFS= read -r zip; do
    local base dir tmp img fname folder_name target
    base="$(basename "$zip" .zip)"
    log "Processing zip: $base"

    if [[ $base =~ ^(.+)\ \([0-9]{4}\)$ ]]; then
      dir="$TV_DST/$base"
      mkdir -p "$dir"
      unzip -q -o "$zip" -d "$dir"
      find "$dir" -type f -iname "*.txt" -delete
      rm -f "$zip"
      log "Case 1 done -> $dir"
      continue
    fi

    # "Title (YYYY) · Set #123 [user].zip" or "Any Name Set [user].zip".
    # The zip name may lack a year, so file each image by its own name.
    if [[ $base =~ \ Set(\ #[0-9]+)?\ \[[^]]+\]$ ]]; then
      sort_set_archive "$zip"
      continue
    fi

    if [[ $base =~ (.+)\ set\ by\ .+\ -\ [0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
      tmp="$(mktemp -d)"
      unzip -q -o "$zip" -d "$tmp"

      img="$(find "$tmp" -type f \( \
        -iname "*.jpg" -o -iname "*.jpeg" -o \
        -iname "*.png" -o -iname "*.webp" \) -print -quit)"

      if [[ -f "${img:-}" ]]; then
        fname="$(basename "${img%.*}")"
        if [[ $fname =~ ^(.+)\ \(([0-9]{4})\) ]]; then
          folder_name="${BASH_REMATCH[1]} (${BASH_REMATCH[2]})"
        else
          folder_name="$fname"
        fi

        target="$TV_DST/$folder_name"
        mkdir -p "$target"
        log "  Moving all files -> $target"
        find "$tmp" -type f -print0 | while IFS= read -r -d "" f; do
          move_unique "$f" "$target" >/dev/null
        done
        rm -rf "$tmp" "$zip"
        log "Case 2 done -> $target"
      else
        log "No image found - skipping $zip"
        rm -rf "$tmp"
      fi
    else
      log "No pattern matched -> $base"
    fi
  done

  log "=== TV DONE ==="
}

sort_movies
sort_tv
log "=== ALL DONE ==="
