#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
magnetix - RSS magnet link downloader

Reads a showRSS feed, picks out episodes of the series on your watchlist
and queues them on a Transmission daemon through its JSON-RPC API.

Interactive terminal : modern UI via `rich` (optional: apt install python3-rich)
cron / log file      : plain timestamped lines, no colour, never prompts

License  | 3-Clause BSD License (see LICENSE)
Depends  | python >= 3.8, feedparser; rich (optional)
"""

import argparse
import base64
import contextlib
import fcntl
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import feedparser

VERSION = "v4.1"

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
DIRECTORY = Path(__file__).resolve().parent / "data" / "magnetix"
WATCHLIST = DIRECTORY / "series.db"       # "Show Name|Folder (Year-)/S01/"
BLACKLIST = DIRECTORY / "blacklist.db"    # one keyword per line
HISTORY = DIRECTORY / "history.json"      # hashes + episodes already queued
QUEUE = DIRECTORY / "queue.json"          # magnets not yet accepted by Transmission
AUTHFILE = DIRECTORY / "rpc.auth"         # Transmission password (chmod 600)
LOCKFILE = DIRECTORY / ".lock"
LEGACY_LOG = DIRECTORY / "torrent.log"    # v3 files, imported once
LEGACY_DB = DIRECTORY / "torrent.db"

RSS_URL = "https://showrss.info/other/all.rss"
HTTP_TIMEOUT = 15
HISTORY_DAYS = 30         # forget queued hashes/episodes after this many days
BL_FILTER = True          # apply blacklist.db
ONE_PER_EPISODE = True    # only take the first acceptable release of an episode

# Transmission
RPC_ENABLED = True
RPC_URL = "http://127.0.0.1:9091/transmission/rpc"   # your Transmission host
RPC_USER = "transmission"
# Password: environment variable MAGNETIX_RPC_PASS, else the contents of AUTHFILE.
# Leave both empty if RPC authentication is disabled.

# If set, each torrent is saved to DOWNLOAD_ROOT/<folder from series.db>/Sxx
# (season taken from the release). None = Transmission's default directory.
DOWNLOAD_ROOT = None      # e.g. "/srv/media/TV"


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
@dataclass
class Row:
    status: str        # NEW, FILTERED, EXISTING, HAVE EP, QUEUED, DUPLICATE, ...
    title: str         # release name
    show: str = ""
    ep: str = ""
    note: str = ""


class PlainUI:
    """For cron and log files: one timestamped line per event, no colour."""

    def __init__(self, verbose):
        self.verbose = verbose

    def _p(self, tag, text):
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {tag:<9}  {text}", flush=True)

    def header(self, info):
        self._p("START", f"magnetix {VERSION}" + ("  [dry run]" if info["dry_run"] else ""))

    def config(self, watchlist, blacklist, latest):
        if self.verbose:
            self._p("WATCHING", ", ".join(s["name"] for s in watchlist))
            self._p("BLOCKING", ", ".join(blacklist) or "-")

    def busy(self, _msg):
        return contextlib.nullcontext()

    def warn(self, msg):
        self._p("WARN", msg)

    def error(self, msg):
        self._p("ERROR", msg)

    def matches(self, rows, stats):
        for r in rows:
            if r.status == "NEW" or self.verbose:
                self._p(r.status, r.title + (f"  ({r.note})" if r.note else ""))

    def transmission(self, rows):
        for r in rows:
            self._p(r.status, r.title + (f"  ({r.note})" if r.note else ""))

    def footer(self, stats, elapsed):
        self._p("DONE", f"{stats['matched']} matched, {stats['new']} new, {stats['sent']} sent, "
                        f"{stats['pending']} pending  ({elapsed:.1f}s)")


class RichUI:
    """Interactive terminal dashboard. Output only; it never asks for input."""

    ACCENT = "cyan"
    STYLE = {
        "NEW": ("✚", "bold green"), "FILTERED": ("⊘", "red"), "EXISTING": ("•", "bright_black"),
        "HAVE EP": ("◐", "yellow"), "QUEUED": ("✓", "bold green"), "DUPLICATE": ("↺", "yellow"),
        "REJECTED": ("✗", "red"), "FAILED": ("✗", "bold red"), "KEPT": ("⏸", "yellow"),
        "WOULD ADD": ("→", "cyan"),
    }

    def __init__(self, verbose, console=None):
        from rich import box
        from rich.align import Align
        from rich.console import Console, Group
        from rich.panel import Panel
        from rich.table import Table
        from rich.text import Text
        self.box, self.Align, self.Group = box, Align, Group
        self.Panel, self.Table, self.Text = Panel, Table, Text
        self.c = console or Console(highlight=False)
        self.verbose = verbose

    # -- building blocks ---------------------------------------------------
    def _panel(self, body, title, subtitle=None, color="bright_black", height=None):
        T = self.Text
        if isinstance(subtitle, str):
            subtitle = T(subtitle, style="bright_black")
        return self.Panel(body, title=T(title, style=f"bold {self.ACCENT}"), title_align="left",
                          subtitle=subtitle, subtitle_align="right", box=self.box.ROUNDED,
                          border_style=color, padding=(0, 1), height=height)

    @property
    def wide(self):
        return self.c.width >= 90     # below this, panels stack instead of sitting side by side

    def _table(self, *cols):
        t = self.Table(box=self.box.SIMPLE_HEAD, expand=True, show_edge=False, pad_edge=False,
                       header_style="bold bright_black", border_style="bright_black", padding=(0, 1))
        for name, kw in cols:
            t.add_column(name, **kw)
        return t

    # -- sections ----------------------------------------------------------
    def header(self, info):
        T = self.Text
        from rich.rule import Rule
        top = self.Table.grid(expand=True)
        top.add_column(no_wrap=True)
        top.add_column(justify="right", no_wrap=True)
        top.add_row(T.assemble(("◆ MAGNETIX", f"bold {self.ACCENT}"), ("  RSS Magnet Links Downloader", "bold")),
                    T.assemble((time.strftime("%a %d %b %Y · %H:%M"), "bright_black"), "  ",
                               (f" {VERSION} ", f"bold black on {self.ACCENT}")))
        desc = T("Queues new showRSS episodes from your watchlist on Transmission.",
                 style="dim", overflow="ellipsis", no_wrap=True)

        meta = self.Table.grid(expand=True, padding=(0, 1))
        for _ in range(2):
            meta.add_column(width=9, style="bright_black", no_wrap=True)
            meta.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        mode = (T(" DRY RUN ", style="bold black on yellow") if info["dry_run"] else T("● live", style="green"))
        queue = T(f"{info['queue']} pending", style="yellow") if info["queue"] else T("empty", style="dim")
        meta.add_row("Feed", info["feed"], "Revision", info["revision"])
        meta.add_row("RPC", info["rpc"], "License", "3-Clause BSD")
        meta.add_row("Mode", mode, "Depends", "python3 · feedparser · rich")
        meta.add_row("History", f"{info['hashes']} releases · {info['episodes']} episodes", "Queue", queue)

        body = self.Group(top, desc, Rule(style="bright_black"), meta)
        self.c.print(self.Panel(body, box=self.box.ROUNDED, border_style=self.ACCENT, padding=(0, 1)))

    def config(self, watchlist, blacklist, latest):
        T = self.Text
        wl = self._table(("Series", {"no_wrap": True, "style": "bold"}),
                         ("Library folder", {"ratio": 1, "no_wrap": True, "overflow": "ellipsis", "style": "dim"}),
                         ("Last queued", {"no_wrap": True, "justify": "right"}))
        for s in watchlist:
            last = latest.get(s["key"])
            wl.add_row(s["name"], s["folder"] or "—", T(last, style="green") if last else T("—", style="bright_black"))

        if not self.wide:   # stacked: blacklist as a single line
            bl = (T("    ").join(T.assemble(("⊘ ", "red"), (b, "")) for b in blacklist) if blacklist
                  else T("filter off" if not BL_FILTER else "empty", style="dim"))
            self.c.print(self._panel(wl, "Watchlist", f"{len(watchlist)} series"))
            self.c.print(self._panel(bl, "Blacklist", f"{len(blacklist)} rules"))
            return

        bl = self._table(("Keyword", {"ratio": 1, "no_wrap": True, "overflow": "ellipsis"}))
        for b in blacklist:
            bl.add_row(T.assemble(("⊘ ", "red"), (b, "")))
        if not blacklist:
            bl.add_row(T("filter off" if not BL_FILTER else "empty", style="dim"))
        height = max(len(watchlist), len(blacklist), 1) + 4   # rows + header + rule + 2 borders: equal boxes
        grid = self.Table.grid(expand=True, padding=(0, 1))
        grid.add_column(ratio=3)
        grid.add_column(ratio=1)
        grid.add_row(self._panel(wl, "Watchlist", f"{len(watchlist)} series", height=height),
                     self._panel(bl, "Blacklist", f"{len(blacklist)} rules", height=height))
        self.c.print(grid)

    def busy(self, msg):
        return self.c.status(self.Text(msg + "…", style="dim"), spinner="dots12", spinner_style=self.ACCENT)

    def warn(self, msg):
        self.c.print(self._panel(self.Text(msg, style="yellow"), "⚠ Warning", color="yellow"))

    def error(self, msg):
        self.c.print(self._panel(self.Text(msg, style="red"), "✗ Error", color="red"))

    RESULT_W = 13   # status column width, shared by Feed and Transmission so the right edges line up

    def matches(self, rows, stats):
        T = self.Text
        shown = rows if self.verbose else [r for r in rows if r.status == "NEW"]
        sub = f"{stats['items']} items · {stats['matched']} matched"
        if shown:
            t = self._table(("", {"width": 1, "no_wrap": True}),
                            ("Show", {"no_wrap": True, "max_width": 20, "overflow": "ellipsis"}),
                            ("Episode", {"no_wrap": True}),
                            ("Release", {"ratio": 1, "no_wrap": True, "overflow": "ellipsis"}),
                            ("Status", {"justify": "right", "no_wrap": True, "min_width": self.RESULT_W}))
            for r in shown:
                icon, style = self.STYLE.get(r.status, ("·", ""))
                new = r.status == "NEW"
                t.add_row(T(icon, style=style), T(r.show, style="bold" if new else "bright_black"),
                          T(r.ep or "—", style=self.ACCENT if new else "bright_black"),
                          T(r.title, style="" if new else "bright_black"),
                          T(r.note or r.status.lower(), style=style))
            body = t
        elif not stats["items"]:
            body = self.Align.center(T("feed returned nothing", style="yellow"))
        elif not stats["matched"]:
            body = self.Align.center(T("nothing in the feed matches your watchlist", style="dim"))
        else:
            body = self.Align.center(T.assemble(("✓ up to date", "green"),
                                                (f"  ·  {stats['matched']} matching, all handled  ·  -v lists them", "dim")))
        self.c.print(self._panel(body, "Feed", sub))

    def transmission(self, rows):
        T = self.Text
        t = self._table(("", {"width": 1, "no_wrap": True}),
                        ("Release", {"ratio": 1, "no_wrap": True, "overflow": "ellipsis"}),
                        ("Result", {"justify": "right", "no_wrap": True, "min_width": self.RESULT_W}))
        for r in rows:
            icon, style = self.STYLE.get(r.status, ("·", ""))
            t.add_row(T(icon, style=style), T(r.title), T(r.note or r.status.lower(), style=style))
        bad = any(r.status in ("FAILED", "KEPT") for r in rows)
        self.c.print(self._panel(t, "Transmission", urlparse(RPC_URL).netloc, color="yellow" if bad else "bright_black"))

    def footer(self, stats, elapsed):
        T = self.Text
        spec = (("new", stats["new"], "green"), ("filtered", stats["filtered"], "red"),
                ("known", stats["known"], "white"), ("sent", stats["sent"], self.ACCENT),
                ("pending", stats["pending"], "yellow"))
        grid = self.Table.grid(expand=True)
        for _ in spec:
            grid.add_column(ratio=1, justify="center")
        grid.add_row(*[T(str(v), style=f"bold {c}" if v else "bright_black") for _, v, c in spec])
        grid.add_row(*[T(label, style="dim") for label, _, _ in spec])
        ok = not stats["pending"]
        sub = T.assemble(("✓ finished" if ok else "⏸ pending, retried next run", "green" if ok else "yellow"),
                         (f" · {elapsed:.1f}s", "bright_black"))
        self.c.print(self._panel(grid, "Summary", sub, color="bright_black" if ok else "yellow"))
        self.c.print()


def make_ui(args):
    if not args.plain and sys.stdout.isatty():
        try:
            return RichUI(args.verbose)
        except ImportError:
            pass  # rich not installed: fall back quietly
    return PlainUI(args.verbose)


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------
def read_lines(path):
    """Non-empty, non-comment lines of a text file; [] if it does not exist."""
    try:
        with open(path, encoding="utf-8") as f:
            return [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        sys.exit(f"[x] {path} is unreadable ({e}); fix or delete it.")


def write_json(path, data):
    """Write atomically so a crash never leaves a half-written file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Matching helpers
# --------------------------------------------------------------------------
def norm(text):
    """'Penn & Teller: Fool Us' -> 'penn and teller fool us'"""
    text = text.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def load_watchlist():
    series = []
    for raw in read_lines(WATCHLIST):
        name, _, folder = raw.partition("|")
        if name.strip():
            series.append({"name": name.strip(), "key": norm(name), "folder": folder.strip().strip("/")})
    return sorted(series, key=lambda s: s["key"])


def match_series(entry, watchlist):
    """Match on the feed's show name (or the title), from the start, on whole words.
    'From' matches 'From 4x03' but not 'Escape from Germany'."""
    candidate = norm(entry.get("tv_show_name") or entry.get("title", ""))
    for s in watchlist:
        if candidate == s["key"] or candidate.startswith(s["key"] + " "):
            return s
    return None


EP_PATTERNS = (re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{1,3})\b", re.I),
               re.compile(r"\b(\d{1,2})x(\d{1,3})\b", re.I))


def parse_episode(*texts):
    for text in texts:
        for pat in EP_PATTERNS:
            m = pat.search(text or "")
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def info_hash_of(entry, magnet):
    h = entry.get("tv_info_hash")
    if not h:
        m = re.search(r"xt=urn:btih:([0-9a-z]+)", magnet or "", re.I)
        if not m:
            return None
        h = m.group(1)
        if len(h) == 32:  # base32 form -> hex
            try:
                h = base64.b32decode(h.upper()).hex()
            except ValueError:
                return None
    return h.upper()


def download_dir(series, ep):
    if not DOWNLOAD_ROOT or not series["folder"]:
        return None
    parts = [p for p in series["folder"].split("/") if p]
    if ep:
        if re.fullmatch(r"S\d+", parts[-1], re.I):
            parts[-1] = f"S{ep[0]:02d}"
        else:
            parts.append(f"S{ep[0]:02d}")
    return "/".join([DOWNLOAD_ROOT.rstrip("/")] + parts)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
def load_history(now):
    hist = read_json(HISTORY, None)
    if hist is None:
        hist = {"hashes": {}, "episodes": {}}
        for h in read_lines(LEGACY_LOG):           # import v3 torrent.log
            hist["hashes"][h.upper()] = now
    cutoff = now - HISTORY_DAYS * 86400
    for k in ("hashes", "episodes"):
        hist[k] = {key: ts for key, ts in hist.get(k, {}).items() if ts >= cutoff}
    return hist


def load_queue():
    queue = read_json(QUEUE, None)
    if queue is None:
        queue = [{"magnet": m, "title": m[:60], "dir": None} for m in read_lines(LEGACY_DB)]
    return queue


# --------------------------------------------------------------------------
# Feed
# --------------------------------------------------------------------------
def fetch_entries(source):
    if os.path.exists(source):                     # local file, handy for testing
        return feedparser.parse(source).entries
    req = Request(source, headers={"User-Agent": f"magnetix/{VERSION}"})
    with urlopen(req, timeout=HTTP_TIMEOUT) as r:
        feed = feedparser.parse(r.read())
    if feed.bozo and not feed.entries:
        raise ValueError(f"feed could not be parsed: {feed.bozo_exception}")
    return feed.entries


# --------------------------------------------------------------------------
# Transmission RPC
# --------------------------------------------------------------------------
class RPCError(Exception):
    def __init__(self, msg, fatal=True):
        super().__init__(msg)
        self.fatal = fatal  # fatal = server unreachable/auth; stop trying this run


class Transmission:
    def __init__(self, url, user, password):
        self.url = url
        self.session_id = None
        self.auth = None
        if password:
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            self.auth = f"Basic {token}"

    def call(self, method, arguments):
        body = json.dumps({"method": method, "arguments": arguments}).encode()
        for _ in range(2):  # second pass after the 409 session-id handshake
            headers = {"Content-Type": "application/json"}
            if self.auth:
                headers["Authorization"] = self.auth
            if self.session_id:
                headers["X-Transmission-Session-Id"] = self.session_id
            try:
                with urlopen(Request(self.url, data=body, headers=headers), timeout=HTTP_TIMEOUT) as r:
                    resp = json.load(r)
            except HTTPError as e:
                if e.code == 409:
                    self.session_id = e.headers.get("X-Transmission-Session-Id")
                    continue
                if e.code == 401:
                    raise RPCError("authentication failed (401) - check user/password")
                raise RPCError(f"HTTP {e.code} from {self.url}")
            except (URLError, OSError, ValueError) as e:
                raise RPCError(f"cannot reach {urlparse(self.url).netloc}: {getattr(e, 'reason', e)}")
            if resp.get("result") != "success":
                raise RPCError(resp.get("result", "unknown error"), fatal=False)
            return resp.get("arguments", {})
        raise RPCError("session handshake failed")

    def add(self, magnet, directory=None):
        args = {"filename": magnet}
        if directory:
            args["download-dir"] = directory
        res = self.call("torrent-add", args)
        return "DUPLICATE" if "torrent-duplicate" in res else "QUEUED"


def rpc_password(ui):
    pw = os.environ.get("MAGNETIX_RPC_PASS")
    if pw:
        return pw
    if AUTHFILE.exists():
        if AUTHFILE.stat().st_mode & 0o077:
            ui.warn(f"{AUTHFILE} is readable by others; run: chmod 600 {AUTHFILE}")
        return AUTHFILE.read_text(encoding="utf-8").strip() or None
    return None


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main(argv=None, ui=None):
    ap = argparse.ArgumentParser(description="Queue watchlisted episodes from showRSS on Transmission. "
                                             "Never prompts; safe to run from cron.")
    ap.add_argument("--clear-history", "--clear-log", action="store_true",
                    help="forget everything already queued (re-adds what is in the feed)")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen; change nothing")
    ap.add_argument("--feed", default=RSS_URL, help="feed URL or local file (default: %(default)s)")
    ap.add_argument("-v", "--verbose", action="store_true", help="also list filtered/already-queued releases")
    ap.add_argument("--plain", "--no-color", action="store_true", help="plain log output even in a terminal")
    args = ap.parse_args(argv)

    started = time.monotonic()
    ui = ui or make_ui(args)
    DIRECTORY.mkdir(parents=True, exist_ok=True)

    # One instance at a time (cron overlap would double-queue)
    lock = open(LOCKFILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        ui.warn("another magnetix run is in progress; exiting.")
        return 0

    now = int(time.time())
    history = {"hashes": {}, "episodes": {}} if args.clear_history else load_history(now)
    queue = load_queue()
    queued_magnets = {q["magnet"] for q in queue}

    ui.header({
        "dry_run": args.dry_run,
        "feed": urlparse(args.feed).netloc or os.path.basename(args.feed),
        "rpc": urlparse(RPC_URL).netloc if RPC_ENABLED else "disabled",
        "revision": time.strftime("%d %b %Y · %H:%M", time.localtime(os.path.getmtime(__file__))),
        "hashes": len(history["hashes"]), "episodes": len(history["episodes"]), "queue": len(queue),
    })

    watchlist = load_watchlist()
    if not watchlist:
        ui.error(f"{WATCHLIST} is empty. Add one series per line, e.g. "
                 "Stranger Things|Stranger Things (2016-)/S05/")
        return 1
    blacklist = [b.lower() for b in read_lines(BLACKLIST)] if BL_FILTER else []

    latest = {}  # most recent episode queued per series, for the watchlist panel
    for key in history["episodes"]:
        show, _, ep_s = key.partition("|")
        latest[show] = max(latest.get(show, ""), ep_s)
    ui.config(watchlist, blacklist, latest)

    try:
        with ui.busy("Fetching feed"):
            entries = fetch_entries(args.feed)
    except Exception as e:  # network, HTTP, parse
        ui.error(f"feed unavailable: {e}")
        entries = []

    rows = []
    stats = dict(items=len(entries), matched=0, new=0, filtered=0, known=0, sent=0, pending=0)
    for entry in entries:
        series = match_series(entry, watchlist)
        magnet = entry.get("link", "")
        if not series or not magnet.startswith("magnet:"):
            continue
        stats["matched"] += 1
        title = entry.get("title", "?")
        raw = entry.get("tv_raw_title") or title
        ep = parse_episode(raw, title)
        ep_s = f"S{ep[0]:02d}E{ep[1]:02d}" if ep else ""
        row = Row("", raw, series["name"], ep_s)

        hit = next((b for b in blacklist if b in raw.lower()), None)
        h = info_hash_of(entry, magnet)
        ep_key = f"{series['key']}|{ep_s}" if ep else None

        if hit:
            row.status, row.note = "FILTERED", hit
            stats["filtered"] += 1
        elif (h and h in history["hashes"]) or magnet in queued_magnets:
            row.status = "EXISTING"
            stats["known"] += 1
        elif ONE_PER_EPISODE and ep_key and ep_key in history["episodes"]:
            row.status, row.note = "HAVE EP", "other release"
            stats["known"] += 1
        else:
            row.status = "NEW"
            stats["new"] += 1
            queue.append({"magnet": magnet, "title": raw, "dir": download_dir(series, ep)})
            queued_magnets.add(magnet)
            if h:
                history["hashes"][h] = now
            if ep_key:
                history["episodes"][ep_key] = now
        rows.append(row)

    ui.matches(rows, stats)

    # Persist before talking to Transmission, so nothing is lost if it fails.
    if not args.dry_run:
        write_json(HISTORY, history)
        write_json(QUEUE, queue)

    exit_code = 0
    if RPC_ENABLED and queue:
        trows = []
        if args.dry_run:
            trows = [Row("WOULD ADD", q["title"], note=q["dir"] or "") for q in queue]
        else:
            client = Transmission(RPC_URL, RPC_USER, rpc_password(ui))
            remaining = []
            with ui.busy("Sending to Transmission"):
                for i, q in enumerate(queue):
                    try:
                        status = client.add(q["magnet"], q.get("dir"))
                        trows.append(Row(status, q["title"]))
                        stats["sent"] += 1
                    except RPCError as e:
                        if e.fatal:
                            trows.append(Row("FAILED", str(e)))
                            remaining = queue[i:]
                            break
                        trows.append(Row("REJECTED", q["title"], note=str(e)))  # bad magnet: drop it
            write_json(QUEUE, remaining)
            if remaining:
                stats["pending"] = len(remaining)
                trows.append(Row("KEPT", f"{len(remaining)} magnet(s) kept in {QUEUE.name}",
                                 note="retried next run"))
                exit_code = 3
        ui.transmission(trows)

    for legacy in (LEGACY_LOG, LEGACY_DB):  # v3 files are imported; retire them
        if not args.dry_run and legacy.exists():
            legacy.rename(legacy.with_suffix(legacy.suffix + ".v3-imported"))

    ui.footer(stats, time.monotonic() - started)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
