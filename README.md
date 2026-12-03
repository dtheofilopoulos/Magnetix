# Magnetix

Magnetix is an ad-free crawler for [showRSS](https://showrss.info/). It matches the feed against your own list of TV series and queues the magnet links on a running [Transmission](https://transmissionbt.com/) daemon through its RPC API. A second task then files finished downloads into your library, notifies you, and removes torrents once they have seeded enough.

| Task | What it does |
| --- | --- |
| `magnetix.py fetch` | Reads the feed and queues new episodes of your watchlist (the default task) |
| `magnetix.py organize` | Moves finished series to `SERIES_ROOT/<folder>/Sxx` and movies to `MOVIES_DIR`, sends Pushover/IFTTT notifications, removes torrents (files kept) when the seed ratio is reached |

It was built to run unattended on a Raspberry Pi from cron, next to a NAS: it never prompts, never hangs (every network call has a timeout), and never loses a magnet link if Transmission is offline.

![Magnetix terminal dashboard](docs/screenshot.png)

## Features

- **Exact series matching** on whole words from the start of the show name, so `From` no longer matches *Escape from…*; `&` and `and` are treated the same.
- **Blacklist** keywords (e.g. `x265`, `1080p`) to skip unwanted releases.
- **One release per episode**: once S05E03 is queued, other releases of it (REPACKs, other groups) are skipped.
- **Nothing is lost**: magnets wait in `queue.json` until Transmission accepts them and are retried on the next run.
- **History** of queued releases and episodes, kept for 30 days by default.
- **Optional download folders** per series and season (`DOWNLOAD_ROOT`).
- **Two output modes**: a terminal dashboard when you run it yourself, plain timestamped log lines under cron.
- **Library organizer**: finished downloads are moved once and you are notified once, even across reboots. On its very first run it adopts torrents that are already finished, without moving them or notifying.
- **No secrets in the script**: passwords and tokens are read from private files or environment variables.

## Install

```sh
git clone https://github.com/dtheofilopoulos/Magnetix.git
cd Magnetix
sudo apt install python3-feedparser python3-rich   # or: pip install -r requirements.txt
chmod u+x magnetix.py
```

`rich` is optional. Without it you get the plain output in the terminal too. `transmission-remote` is no longer needed.

## Configure

1. **Series**: edit `data/magnetix/series.db`, one series per line, optionally followed by `|` and its library folder:

   ```
   Stranger Things|Stranger Things (2016-)/S05/
   The Simpsons|The Simpsons (1989-)/S37/
   ```

2. **Blacklist**: edit `data/magnetix/blacklist.db`, one keyword per line. Lines starting with `#` are ignored in both files.

3. **Transmission**: set `RPC_URL` and `RPC_USER` at the top of `magnetix.py`, then store the password outside the script:

   ```sh
   echo 'your-password' > data/magnetix/rpc.auth
   chmod 600 data/magnetix/rpc.auth
   ```

   or export `MAGNETIX_RPC_PASS` instead. `rpc.auth` is in `.gitignore`, so it is never committed.

4. **Notifications** (organize, optional): put your `pushover.sh` (called as `pushover.sh -a <app> -q <title> -m <message> -p 0`) next to `magnetix.py` and create `data/magnetix/notify.json` (also git-ignored):

   ```json
   {
     "pushover_app": "<pushover app token>",
     "ifttt_url": "https://maker.ifttt.com/trigger/<event>/with/key/<key>"
   }
   ```

   then `chmod 600 data/magnetix/notify.json`. Either key can be left out. The environment variables `MAGNETIX_PUSHOVER_APP` and `MAGNETIX_IFTTT_URL` work too.

### Settings

| Setting | Default | Description |
| --- | --- | --- |
| `RSS_URL` | showRSS all.rss | Feed to read (use your personal showRSS feed if you have one) |
| `HISTORY_DAYS` | `30` | Forget queued releases and episodes after this many days |
| `BL_FILTER` | `True` | Apply `blacklist.db` |
| `ONE_PER_EPISODE` | `True` | Take only the first acceptable release of each episode |
| `RPC_ENABLED` | `True` | Send magnets to Transmission (`False` = only collect them in `queue.json`) |
| `RPC_URL` | `http://127.0.0.1:9091/transmission/rpc` | Transmission RPC endpoint |
| `RPC_USER` | `transmission` | Transmission username |
| `DOWNLOAD_ROOT` | `None` | fetch: if set, download straight to `DOWNLOAD_ROOT/<folder from series.db>/Sxx` |
| `SERIES_ROOT` | `/volume1/Series` | organize: finished series go to `SERIES_ROOT/<folder from series.db>/Sxx` |
| `MOVIES_DIR` | `/volume1/Torrents/_NEW_` | organize: finished movies go here |
| `MOVIE_TAGS` | `YTS.`, `DVDRip`, `BrRip` | organize: a torrent name containing any of these is a movie |
| `REMOVE_AT_RATIO` | `True` | organize: remove torrents (files kept) once Transmission's seed ratio is reached |

## Usage

```sh
./magnetix.py                   # fetch (same as ./magnetix.py fetch)
./magnetix.py organize          # file finished downloads, notify, clean up
./magnetix.py organize -v       # also list torrents that need no action
./magnetix.py fetch --dry-run   # show what would happen, change nothing (both tasks)
./magnetix.py fetch --plain     # log-style output even in a terminal (both tasks)
./magnetix.py fetch --clear-history   # forget history (re-queues what is in the feed)
```

Exit codes: `0` OK, `1` empty watchlist, `2` Transmission unreachable (organize), `3` something is left to retry on the next run.

## Cron

```
*/30 * * * * /path/to/Magnetix/magnetix.py fetch    >> /path/to/Magnetix/magnetix.log 2>&1
*/10 * * * * /path/to/Magnetix/magnetix.py organize >> /path/to/Magnetix/magnetix.log 2>&1
```

The two tasks have separate locks, so they can run at the same minute.

Under cron the output is one timestamped line per event:

```
2026-12-03 18:49:36  START      magnetix v4.1
2026-12-03 18:49:36  NEW        The.Simpsons.S37E08.720p.WEB.h264-ETHEL
2026-12-03 18:49:36  DONE       7 matched, 1 new, 1 sent, 0 pending  (0.4s)
```

## Upgrading from v3

Data now lives in `data/magnetix/` instead of `_magnetic/`. Move `series.db` and `blacklist.db` there. If `torrent.log` and `torrent.db` are in that folder too, the first run imports them and renames them to `*.v3-imported`. `--clear-log` still works but no longer takes a value. The base64 `PASSWORD` setting is gone; use `rpc.auth` instead.

## Bugs & reports

Please open an issue for bugs or feature suggestions.
