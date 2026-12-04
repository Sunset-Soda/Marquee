"""The Podcasts page's data and background work: search, feeds, subscriptions and where you stopped. The same recipe as
qt/podcasts_ctl.py, with listeners instead of signals. See core/podcasts.py."""
from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from gi.repository import GLib

from ..core import podcasts as pc
from ..core.youtube import clock

REFRESH_AFTER = 15 * 60               # seconds before the subscriptions are read again when you come back to the page


def _log(msg: str) -> None:
    print(f"marquee: podcasts: {msg}", file=sys.stderr, flush=True)


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%-d %b %Y") if ts > 0 else ""


class PodcastsModel:
    def __init__(self, win):
        self.win = win
        self.store = pc.Store()
        self.view = "subs"                     # subs | results | show
        self.results_raw: list[dict] = []
        self.feed: dict | None = None          # the show being looked at
        self.busy = False
        self.error = ""
        self.label = ""
        self.listeners: list = []
        self._token = 0
        self._refreshed = 0.0
        self.by_key: dict[str, dict] = {}      # episode key -> episode plus its show, for the player

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    # ---- what the page shows ---------------------------------------------------------------------------
    @property
    def speed(self) -> float:
        return self.store.speed

    def subs(self) -> list[dict]:
        out = [{"url": s["url"], "title": s["title"], "author": s.get("author", ""), "image": s.get("image", ""),
                "unplayed": self.store.unplayed(self.store.cached_feed(s["url"]))} for s in self.store.subs]
        return sorted(out, key=lambda s: s["title"].lower())

    def results(self) -> list[dict]:
        return [dict(r, subscribed=self.store.subscribed(r["feed"])) for r in self.results_raw]

    def show(self) -> dict:
        f = self.feed
        if not f:
            return {}
        return {"url": f["url"], "title": f["title"], "author": f["author"], "image": f["image"], "desc": f["desc"],
                "subscribed": self.store.subscribed(f["url"]), "count": len(f["episodes"])}

    def episodes(self) -> list[dict]:
        f = self.feed
        if not f:
            return []
        out = []
        for e in f["episodes"]:
            pos = self.store.position(e["key"])
            out.append({"key": e["key"], "title": e["title"], "desc": e["desc"], "date": _date(e["published"]),
                        "durText": clock(e["dur"]) if e["dur"] else "", "dur": e["dur"], "played": self.store.is_played(e["key"]),
                        "pos": pos, "progress": min(1.0, pos / e["dur"]) if e["dur"] and pos else 0.0,
                        "number": (f"S{e['season']} E{e['episode']}" if e["season"] and e["episode"] else f"Episode {e['episode']}" if e["episode"] else "")})
        return out

    # ---- background work -------------------------------------------------------------------------------
    def _run(self, label: str, fn, kind: str) -> None:
        self._token += 1
        token = self._token
        self.busy, self.error, self.label = True, "", label
        self.changed()

        def work():
            try:
                data = fn()
            except pc.FeedError as e:
                GLib.idle_add(self._failed, token, str(e))
                return
            except Exception as e:
                _log(f"{label}: {e!r}")
                GLib.idle_add(self._failed, token, f"Couldn’t finish that ({str(e)[:120] or e.__class__.__name__}).")
                return
            GLib.idle_add(self._done, token, kind, data)
        threading.Thread(target=work, daemon=True).start()

    def _done(self, token: int, kind: str, data) -> bool:
        if token != self._token:
            return False                                    # you asked for something else meanwhile
        self.busy = False
        if kind == "results":
            self.results_raw = data
            self.view = "results"
            if not data:
                self.error = "No podcasts found."
        elif kind == "feed":
            self._open(data)
        self.changed()
        return False

    def _failed(self, token: int, message: str) -> bool:
        if token == self._token:
            self.busy, self.error = False, message
            self.changed()
        return False

    def _open(self, feed: dict) -> None:
        self.feed = feed
        for e in feed["episodes"]:
            self.by_key[e["key"]] = dict(e, show=feed["title"], showImage=feed["image"], feed=feed["url"])
        if self.store.subscribed(feed["url"]):
            self.store.save_feed(feed)                      # a subscribed show keeps its newest episode list
            self.store.save()
        self.view = "show"

    # ---- actions ---------------------------------------------------------------------------------------
    def search(self, text: str) -> None:
        """Search podcasts by name, or open a pasted feed address or Apple Podcasts link."""
        kind, value = pc.classify(text)
        if not value:
            return
        if kind == "search":
            self._run(f"Podcasts for “{value}”", lambda: pc.search(value), "results")
        else:
            self._run("Opening the feed…", lambda: pc.load_feed(value), "feed")

    def open_feed(self, url: str) -> None:
        cached = self.store.cached_feed(url)
        if cached:                                          # show what we have at once, then read the latest
            self._open(cached)
            self.changed()
        self._run("Reading the feed…", lambda: pc.load_feed(url), "feed")

    def subscribe(self) -> None:
        if self.feed:
            self.store.subscribe(self.feed)
            self.changed()

    def unsubscribe(self) -> None:
        if self.feed:
            self.store.unsubscribe(self.feed["url"])
            self.changed()

    def back(self) -> None:
        self.error = ""
        self.view = "results" if self.view == "show" and self.results_raw and not self.store.subscribed((self.feed or {}).get("url", "")) else "subs"
        self.changed()

    def show_subs(self) -> None:
        self.error = ""
        self.view = "subs"
        self.changed()

    def refresh_all(self) -> None:
        """Read every subscribed feed again (at most every fifteen minutes)."""
        urls = [s["url"] for s in self.store.subs]
        if not urls or time.time() - self._refreshed < REFRESH_AFTER:
            return
        self._refreshed = time.time()

        def one(u):
            try:
                return pc.load_feed(u)
            except Exception as e:
                _log(f"{u}: {str(e)[:100]}")
                return None

        def work():
            with ThreadPoolExecutor(max_workers=4) as pool:
                feeds = [f for f in pool.map(one, urls) if f]
            GLib.idle_add(self._refreshed_feeds, feeds)
        threading.Thread(target=work, daemon=True).start()

    def _refreshed_feeds(self, feeds) -> bool:
        for f in feeds:
            if self.store.subscribed(f["url"]):
                self.store.save_feed(f)
                for e in f["episodes"]:
                    self.by_key[e["key"]] = dict(e, show=f["title"], showImage=f["image"], feed=f["url"])
        self.store.save()
        self.changed()
        return False

    # ---- playing ---------------------------------------------------------------------------------------
    def episode_info(self, key: str) -> dict:
        e = self.by_key.get(key)
        if not e:
            return {}
        return {"key": key, "title": e["title"], "sub": e["show"], "url": e["audio"], "cover": e.get("image") or e.get("showImage", ""),
                "dur": e["dur"], "pos": self.store.position(key), "feed": e["feed"]}

    def save_position(self, key: str, seconds: float, dur: float) -> None:
        self.store.set_position(key, seconds, dur)
        self.changed()

    def mark_played(self, key: str, played: bool) -> None:
        self.store.mark_played(key, played)
        self.changed()
