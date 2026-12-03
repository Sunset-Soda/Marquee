"""The Shorts page's work off the UI thread: finding Shorts (a search, your subscriptions, a pasted link) and getting each one's
video ready, a couple at a time, so the next ones are waiting when you scroll on. The same recipe as qt/shorts_ctl.py."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from gi.repository import GLib

from ..core import shorts, youtube as yt

SHORTS_AT_ONCE = 2                     # Shorts fetched in the background at the same time
SHORTS_KEEP = 8                        # fetched Shorts kept on disk: the one playing, the last, and those coming


def _log(msg: str) -> None:
    print(f"marquee: shorts: {msg}", file=sys.stderr, flush=True)


class ShortsModel:
    def __init__(self, win):
        self.win = win
        self.items: list[dict] = []
        self.busy = False
        self.error = ""
        self.label = ""
        self.listeners: list = []             # called (UI thread) when the list changes
        self.ready_listeners: list = []       # called with (video id, info or None, message) when a Short is ready or failed
        self._token = 0
        self._more_busy = False
        self._recs_cache = None
        self._info: dict[str, dict] = {}      # video id -> what the player needs, for fetched Shorts
        self._queue: list[tuple[str, dict]] = []
        self._running: set[str] = set()

    @property
    def yt(self):
        return self.win.yt

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    @property
    def has_subscriptions(self) -> bool:
        return bool(self.yt.store.subs)

    # ---- finding Shorts ---------------------------------------------------------------------------------
    def _run(self, label: str, fn) -> None:
        self._more_busy = False
        self._token += 1
        token = self._token
        self.busy, self.error, self.label = True, "", label
        self.changed()

        def work():
            try:
                rows = fn()
                err = "" if rows else "No Shorts found."
            except Exception as e:
                rows, err = [], str(e) or e.__class__.__name__
                _log(f"{label}: {err}")
            GLib.idle_add(self._done, token, rows, err)
        threading.Thread(target=work, daemon=True).start()

    def _done(self, token: int, rows, err: str) -> bool:
        if token != self._token:
            return False                                       # a newer search replaced this one
        self.items = [dict(r) for r in rows]
        self.busy, self.error = False, err
        self.changed()
        for fn in list(self.ready_listeners):
            fn("", None, "loaded")
        return False

    def _recs(self) -> list[dict]:
        """YouTube's recommendations for your account, when a browser login is set (kept ten minutes; [] when unavailable)."""
        dlp = self.yt.dlp
        if not getattr(dlp, "browser", ""):
            return []
        now = time.time()
        if self._recs_cache and now - self._recs_cache[0] < 600:
            return self._recs_cache[1]
        try:
            recs = dlp.recommended(40)
        except Exception as e:
            _log(f"recommendations unavailable: {str(e)[:160]}")
            recs = []
        self._recs_cache = (now, recs)
        return recs

    def for_you(self) -> None:
        dlp, store = self.yt.dlp, self.yt.store
        subs, hist = list(store.subs), list(store.history)
        self._run("For you", lambda: shorts.for_you(dlp, subs, hist, recs=self._recs()))

    def more(self) -> None:
        """Add more new Shorts to the end of the list (called as you near the end), without moving you."""
        if self._more_busy or self.busy or not self.items:
            return
        self._more_busy = True
        token = self._token
        dlp, store = self.yt.dlp, self.yt.store
        subs, hist = list(store.subs), list(store.history)

        def work():
            try:
                rows = shorts.for_you(dlp, subs, hist, recs=self._recs())
            except Exception as e:
                _log(f"more: {e}")
                rows = []
            GLib.idle_add(self._more, token, rows)
        threading.Thread(target=work, daemon=True).start()

    def _more(self, token: int, rows) -> bool:
        self._more_busy = False
        if token != self._token:
            return False
        have = {r["id"] for r in self.items}
        fresh = [dict(r) for r in rows if r["id"] not in have]
        if fresh:
            self.items = self.items + fresh
            self.changed()
        return False

    def similar(self, title: str) -> None:
        dlp = self.yt.dlp
        self._run("More like this", lambda: shorts.more_like(dlp, title))

    def search(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        kind, ident = yt.parse_url(text)
        dlp = self.yt.dlp
        if kind == "video":                                   # a pasted Shorts (or video) link
            self._run("Your link", lambda: [{"id": ident, "title": "", "channel": "", "channelId": "", "thumb": yt.thumb_for(ident),
                                             "dur": 0.0, "views": 0, "published": 0.0, "live": False, "short": True}])
        elif kind == "channel":
            def channel():
                cid = ident if ident.startswith("UC") else dlp.resolve_channel(ident)["id"]
                return shorts.channel_shorts(dlp, cid, 30)
            self._run("That channel’s Shorts", channel)
        else:
            self._run(f"Shorts for “{text}”", lambda: shorts.search_shorts(dlp, text, 24))

    def channel(self, channel_id: str, name: str) -> None:
        if channel_id:
            dlp = self.yt.dlp
            self._run(f"{name or 'This channel'}’s Shorts", lambda: shorts.channel_shorts(dlp, channel_id, 30))

    # ---- getting a Short's video ready -----------------------------------------------------------------
    def info(self, vid: str):
        """What the player needs for this Short, if it has been fetched (and its file is still there)."""
        got = self._info.get(vid)
        if got and (not got.get("file") or Path(got["file"]).exists()):
            return got
        return None

    def address(self, info: dict) -> str:
        return self.yt._address(info)

    def want(self, vid: str, known: dict, now: bool) -> None:
        """Get a Short's stream: right now for the one you are on, or queued (a couple at a time) for those coming up."""
        if self.info(vid):
            if now:
                self._tell(vid, self._info[vid], "")
            return
        self._info.pop(vid, None)                              # its file is gone: fetch it again
        if vid in self._running:
            return                                             # already on its way; the page hears when it lands
        self._queue = [q for q in self._queue if q[0] != vid]
        if now:
            self._start(vid, known)
        else:
            self._queue.append((vid, known))
            self._pump()

    def drop_queue(self) -> None:
        """Forget the Shorts waiting their turn (you jumped somewhere else); those already being fetched carry on."""
        self._queue = []

    def _pump(self) -> None:
        while self._queue and len(self._running) < SHORTS_AT_ONCE:
            vid, known = self._queue.pop(0)
            self._start(vid, known)

    def _start(self, vid: str, known: dict) -> None:
        self._running.add(vid)
        store, dlp = self.yt.store, self.yt.dlp
        quality, speed = store.quality, store.speed
        dlp.keep = max(store.keep_count, SHORTS_KEEP)

        def work():
            try:
                info = dlp.resolve_short(vid, dict(known), quality=quality, speed=speed)
                GLib.idle_add(self._fetched, vid, info, "")
            except Exception as e:
                _log(f"{vid}: {e}")
                GLib.idle_add(self._fetched, vid, None, str(e) or e.__class__.__name__)
        threading.Thread(target=work, daemon=True).start()

    def _fetched(self, vid: str, info, msg: str) -> bool:
        self._running.discard(vid)
        if info:
            self._info[vid] = info
        self._tell(vid, info, msg)
        self._pump()
        return False

    def _tell(self, vid: str, info, msg: str) -> None:
        for fn in list(self.ready_listeners):
            fn(vid, info, msg)
