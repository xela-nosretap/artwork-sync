# Plex artwork

Files artwork into Kometa's assets folder and keeps its folder names matched to
Sonarr and Radarr.

## Artwork sync (Docker)

1. Create these folders, owned by the user in `PUID`/`PGID`:
   `${DOCKER}/kometa/incoming` and `${DOCKER}/artwork-sync`.
2. Create a stack from `compose.yml`, with an `.env` based on `.env.example`.
3. Open port 10010. It starts in report-only mode and changes nothing until
   `REPORT_ONLY=false`.

Copy zips and loose images into `kometa/incoming/tv` or `kometa/incoming/movies`. Artwork that
clearly matches one title is filed as WebP. Files already there are picked up when
the container starts. Anything else waits on the page.
Folder renames are checked daily at 05:30 and always wait for approval.

The page has no login, so don't expose it outside your home network.

| Setting | Default | |
|---|---|---|
| `REPORT_ONLY` | `true` | Only `false` allows changes |
| `SYNC_TIME` | `05:30` | Daily folder name check |
| `QUIET_START`, `QUIET_END` | `06:25`, `07:30` | No changes while Kometa runs |
| `KEEP_DAYS` | `30` | How long processed zips and replaced images are kept |
| `SONARR_URL`, `RADARR_URL` | `http://sonarr:8989`, `http://radarr:7878` | |
| `APPRISE_URL` | | Turns on a daily reminder, for example `http://apprise:8000/notify/KEY` |
| `APPRISE_TAG` | | Only notify services with this tag |
| `NOTIFY_TIME` | `09:00` | When the reminder is sent, if artwork needs a folder name |
| `PAGE_URL` | | Address of this page, added to the reminder |

Tests: `pip install -r requirements.txt && python -m unittest discover -s tests -t .`

## Shell scripts

`processplex.sh` is the original version, run by hand on a Mac.
