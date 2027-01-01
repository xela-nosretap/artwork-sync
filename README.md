# Plex artwork

Files artwork into Kometa's assets folder and keeps its folder names matched to
Sonarr and Radarr.

## Artwork sync (Docker)

1. Create these folders, owned by the user in `PUID`/`PGID`:
   `${DOCKER}/kometa/incoming` and `${DOCKER}/artwork-sync`.
2. Create a stack from `compose.yml`, with an `.env` based on `.env.example`.
3. Open port 10010. It starts in report-only mode. Imports, discards, renames and expiry are disabled until
   `REPORT_ONLY=false`.

Copy zips and loose images into `kometa/incoming/tv` or `kometa/incoming/movies`. Artwork that
clearly matches one title is filed as WebP. Files already there are picked up when
the container starts. Anything else waits on the page.
Folder renames are checked daily at 05:30 and always wait for approval.

The page has no login, so don't expose it outside your home network.

| Setting | Default | |
|---|---|---|
| `REPORT_ONLY` | `true` | Only `false` allows artwork changes |
| `SYNC_TIME` | `05:30` | Daily folder name check |
| `QUIET_START`, `QUIET_END` | `06:25`, `07:30` | No changes while Kometa runs |
| `KEEP_DAYS` | `30` | How long processed zips and replaced images are kept |
| `SONARR_URL`, `RADARR_URL` | `http://sonarr:8989`, `http://radarr:7878` | |
| `APPRISE_URL` | | Turns on a daily reminder, for example `http://apprise:8000/notify/KEY` |
| `APPRISE_TAG` | | Only notify services with this tag |
| `NOTIFY_TIME` | `09:00` | When the reminder is sent, if artwork needs a folder name |
| `PAGE_URL` | | Address of this page, added to the reminder |

Tests: `pip install -r requirements.txt && python -m unittest discover -s tests -t .`

## Recovery and review

- The first start upgrades the existing SQLite database in place. Keep the
  entire data mount together when backing up or restoring.
- A different image for an already held role gets a separate review entry.
  Choose one to file and discard unwanted alternatives. These entries stay
  manual even when the title later appears in Sonarr or Radarr.
- Corrupt images and partially successful archives go to
  `/data/failed/<tv or movies>/<unique folder>/` with their original names.
  Good images already filed stay in place. Failed originals never expire.
  Check Recent activity, correct the problem, then move the file back to
  the matching incoming folder. Daily Apprise reminders include failed files.
- Temporary import errors retry after 5, 15 and 60 minutes, then the original
  goes to failed. If a library is offline, incoming files wait for it.
- Imports resume between images after quiet time or a restart. Folder checks,
  approved renames and review actions are queued in SQLite. Test notifications
  are never replayed. Starting in report-only mode refuses queued artwork changes.
  Logs, scan results, hidden proposals and reminder state can still update.
- Startup checks for missing and untracked review files and interrupted
  renames. Check Recent activity for anything needing manual attention.

## Shell scripts

`processplex.sh` is the original version, run by hand on a Mac.
