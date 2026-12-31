#!/usr/bin/env bash
# Start the image against a stand-in for Sonarr and Radarr and file one poster.
set -euo pipefail

image=$1
work=$(mktemp -d)
net="artwork-smoke-$$"
trap 'docker logs app-$$ 2>&1 || true; docker rm -f app-$$ arr-$$ >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true' EXIT
mkdir -p "$work"/{incoming,assets}/{tv,movies} "$work/data" "$work/arr/api/v3"
echo '[{"tvdbId":1,"tmdbId":2,"title":"Test: Show","year":2020,"path":"/tv/Test Show (2020)"}]' > "$work/arr/api/v3/series"
echo '[{"tmdbId":3,"title":"Test Film","year":2021,"path":"/movies/T/Test Film (2021)"}]' > "$work/arr/api/v3/movie"

docker network create "$net" >/dev/null
docker run -d --name "arr-$$" --network "$net" --network-alias arr -v "$work/arr:/srv:ro" \
  "$image" python -m http.server 8000 --directory /srv >/dev/null
docker run -d --name "app-$$" --network "$net" --user "$(id -u):$(id -g)" \
  -e SONARR_URL=http://arr:8000 -e RADARR_URL=http://arr:8000 -e SONARR_API_KEY=x -e RADARR_API_KEY=x \
  -e REPORT_ONLY=false -e POLL_SECONDS=1 -e SETTLE_SECONDS=1 -e QUIET_START=00:00 -e QUIET_END=00:00 \
  -v "$work/incoming:/incoming" -v "$work/assets:/assets" -v "$work/data:/data" "$image" >/dev/null

docker run --rm --user "$(id -u):$(id -g)" -v "$work/incoming:/incoming" "$image" \
  python -c "from PIL import Image; Image.new('RGB',(20,30)).save('/incoming/tv/Test - Show (2020) - Season 1.jpg')"

poster="$work/assets/tv/Test Show (2020)/Season01.webp"
for _ in $(seq 1 30); do
  if [[ -s "$poster" ]]; then
    docker exec "app-$$" python -c "import urllib.request as u; assert b'Filed 1 image' in u.urlopen('http://127.0.0.1:8080/?tab=activity').read()"
    docker exec "app-$$" python -c "import os,urllib.request as u; b=os.environ['BUILD_NUMBER']; assert b and f'Build {b}<'.encode() in u.urlopen('http://127.0.0.1:8080/').read()"
    echo "Smoke test passed"
    exit 0
  fi
  sleep 1
done
echo "Smoke test failed: $poster was not created" >&2
exit 1
