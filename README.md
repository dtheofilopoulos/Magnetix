# Magnetix

Magnetix is an ad-free crawler for [showRSS](https://showrss.info/). It matches the feed against your own list of TV series and queues the magnet links on a running [Transmission](https://transmissionbt.com/) daemon through its RPC API.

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
- **No secrets in the script**: the Transmission password is read from a file or an environment variable.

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
| `DOWNLOAD_ROOT` | `None` | If set, save to `DOWNLOAD_ROOT/<folder from series.db>/Sxx` |

## Usage

```sh
./magnetix.py              # normal run
./magnetix.py -v           # also list filtered and already-queued releases
./magnetix.py --dry-run    # show what would happen, change nothing
./magnetix.py --plain      # log-style output even in a terminal
./magnetix.py --clear-history   # forget history (re-queues what is in the feed)
```

Exit codes: `0` OK, `1` empty watchlist, `3` magnets left pending because Transmission could not be reached.

## Cron

```
*/30 * * * * /path/to/Magnetix/magnetix.py >> /path/to/Magnetix/magnetix.log 2>&1
```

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
