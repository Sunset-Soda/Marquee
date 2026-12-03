"""YouTube Music's data and background work for the GTK page. The same core as the Qt version (core/ytmusic.py); this does what
qt/ytmusic_ctl.py does with signals, using the GLib main loop instead."""
from __future__ import annotations

import sys
import threading
import time

from gi.repository import GLib

from ..core import ytmusic as ytm

KINDS = ("songs", "albums", "artists", "playlists")
STREAM_TTL = 4 * 3600                 # YouTube addresses last about six hours; reuse them for four


def _log(msg: str) -> None:
    print(f"marquee: ytmusic: {msg}", file=sys.stderr, flush=True)


class YtmModel:
    """Search results, the album / artist / playlist pages opened from them, recently played, and finding a song's audio.
    `listeners` are called on the UI thread whenever anything changed."""

    def __init__(self, win):
        self.win = win
        self.api = ytm.YtMusic()
        self.store = ytm.Store()
        self.listeners: list = []
        self.query = ""
        self.kind = "songs"
        self.res: dict[str, list[dict]] = {k: [] for k in KINDS}
        self.loaded: set[str] = set()
        self.stack: list[dict] = []                 # pages opened from search: album, artist, playlist; the last one shows
        self.known: dict[str, dict] = {}
        self.busy: set[str] = set()
        self.error = ""
        self._token = 0
        self._latest: dict[str, int] = {}
        self._streams: dict[str, tuple[float, dict]] = {}     # video id -> (when, stream): replays and the next song start at once
        self._inflight: set[str] = set()
        self._remember(self.store.recent)

    # ---- plumbing --------------------------------------------------------------------------------------
    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    def _remember(self, tracks) -> None:
        for t in tracks or []:
            if isinstance(t, dict) and t.get("id"):
                self.known[t["id"]] = t

    def job(self, key: str, fn, done) -> None:
        """Run fn off the UI thread, then done(result) on it; a newer request for the same key wins."""
        self.busy.add(key)
        self._token += 1
        token = self._latest[key] = self._token
        self.error = ""
        self.changed()

        def work():
            try:
                data = fn()
            except Exception as e:
                GLib.idle_add(self._failed, key, token, str(e) or e.__class__.__name__)
                return
            GLib.idle_add(self._finished, key, token, data, done)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, key: str, token: int, data, done) -> None:
        if self._latest.get(key) != token:
            return
        self.busy.discard(key)
        done(data)
        self.changed()

    def _failed(self, key: str, token: int, msg: str) -> None:
        if self._latest.get(key) != token:
            return
        _log(f"{key}: {msg}")
        self.busy.discard(key)
        self.error = msg
        if key.startswith("v:"):
            for page in self.stack:
                if page["key"] == key[2:]:
                    page["loading"], page["error"] = False, msg
        self.changed()

    # ---- what the page shows ---------------------------------------------------------------------------
    @property
    def view(self) -> dict:
        return self.stack[-1] if self.stack else {}

    @property
    def searched(self) -> bool:
        return bool(self.query)

    @property
    def busy_search(self) -> bool:
        return any(k.startswith("s:") for k in self.busy)

    @property
    def recent(self) -> list[dict]:
        return self.store.recent

    # ---- searching -------------------------------------------------------------------------------------
    def search(self, query: str) -> None:
        q = query.strip()
        if not q:
            return
        self.query = q
        self.res = {k: [] for k in KINDS}
        self.loaded = set()
        self.stack = []
        self._fetch(self.kind)
        self.changed()

    def show_kind(self, kind: str) -> None:
        if kind not in KINDS:
            return
        self.kind = kind
        if self.query and kind not in self.loaded:
            self._fetch(kind)
        self.changed()

    def _fetch(self, kind: str) -> None:
        q = self.query

        def done(data):
            self.res[kind] = data
            self.loaded.add(kind)
            if kind == "songs":
                self._remember(data)
                if data:
                    self.prefetch(data[0]["id"])       # the top song is the likeliest click: have its stream ready
        self.job(f"s:{kind}", lambda: self.api.search(q, kind), done)

    # ---- album, artist and playlist pages --------------------------------------------------------------
    def _open(self, typ: str, ident: str, title: str, cover: str, fn) -> None:
        key = f"{typ}:{ident}"
        page = {"key": key, "type": typ, "id": ident, "title": title, "cover": cover, "loading": True, "error": ""}
        self.stack.append(page)

        def done(data):
            page.update(data)
            page["loading"] = False
            self._remember(data.get("tracks"))
            self._remember(data.get("songs"))
            first = (data.get("tracks") or data.get("songs") or [None])[0]
            if first:
                self.prefetch(first["id"])
        self.job(f"v:{key}", fn, done)
        self.changed()

    def open_album(self, browse_id: str, title: str = "", cover: str = "") -> None:
        self._open("album", browse_id, title, cover, lambda: self.api.album(browse_id))

    def open_artist(self, channel_id: str, name: str = "", cover: str = "") -> None:
        if channel_id:
            self._open("artist", channel_id, name, cover, lambda: self.api.artist(channel_id))

    def open_playlist(self, playlist_id: str, title: str = "", cover: str = "") -> None:
        self._open("playlist", playlist_id, title, cover, lambda: self.api.playlist(playlist_id))

    def back(self) -> None:
        if self.stack:
            self.stack.pop()
            self.changed()

    def home(self) -> None:
        """Back to the start page: forget the search and anything opened from it."""
        self.stack, self.query, self.error = [], "", ""
        self.res, self.loaded = {k: [] for k in KINDS}, set()
        self.changed()

    def retry(self) -> None:
        if self.stack:
            page = self.stack.pop()
            fn = {"album": self.open_album, "artist": self.open_artist, "playlist": self.open_playlist}.get(page["type"])
            if fn:
                fn(page["id"], page["title"], page["cover"])
        elif self.query:
            self._fetch(self.kind)

    def clear_recent(self) -> None:
        self.store.clear_recent()
        self.changed()

    # ---- finding a song's audio ------------------------------------------------------------------------
    def cached(self, vid: str):
        got = self._streams.get(vid)
        return got[1] if got and time.time() - got[0] < STREAM_TTL else None

    def resolve(self, track_id: str, done, failed) -> None:
        """Look the stream up (a few seconds the first time), then done(info) or failed(message) on the UI thread."""
        t = self.known.get(track_id)
        if not t:
            failed("That track isn’t known any more. Search for it again.")
            return
        vid = t["vid"]
        got = self.cached(vid)
        if got:
            GLib.idle_add(lambda: done(got) and False)
            return
        dlp = self.win.yt.dlp

        def work():
            t0 = time.time()
            try:
                vid2 = self.audio_id(t)
                _log(f"{t.get('title', '')!r}: video {vid2}, kind {t.get('vtype') or 'unknown'}")
                info = dlp.resolve_audio(vid2)
                self._streams[vid] = (time.time(), info)
            except Exception as e:
                GLib.idle_add(lambda: failed(str(e) or e.__class__.__name__) and False)
                return
            self._streams[vid] = (time.time(), info)
            _log(f"{vid}: stream found in {time.time() - t0:.1f}s")
            GLib.idle_add(lambda: done(info) and False)
        threading.Thread(target=work, daemon=True).start()

    def audio_id(self, t: dict) -> str:
        """The video to play for this track: when it may be a music video, the song's own audio version is found and used instead."""
        if t.get("vtype") == ytm.AUDIO:                  # (an album's songs don't say which kind they are: ask)
            return t["vid"]
        vid = t["vid"]
        try:
            better = self.api.audio_version(vid)
        except Exception as e:
            _log(f"{vid}: no audio version found: {e}")
            better = ""
        if better and better != vid:
            _log(f"{vid}: playing the audio version {better}")
            return better
        try:                                              # a single's page can list the video itself: look the song up by name
            same = lambda a, b: " ".join(str(a).lower().split()) == " ".join(str(b).lower().split())
            rows = self.api.search(f"{t.get('title', '')} {t.get('artist', '')}".strip(), "songs", limit=10)
            for want in (ytm.AUDIO, ""):
                for r in rows:
                    if r["vid"] != vid and r.get("vtype") == want and same(r["title"], t.get("title", "")) and same(r["artist"], t.get("artist", "")):
                        _log(f"{vid}: found the song's own track {r['vid']} by searching")
                        return r["vid"]
        except Exception as e:
            _log(f"{vid}: looking the song up failed: {e}")
        _log(f"{vid}: no separate audio version found (YouTube Music says this is it)")
        return vid

    def prefetch(self, track_id: str) -> None:
        """Look up the song after this one while this one plays, so Next and the end of a song are instant."""
        t = self.known.get(track_id) if track_id.startswith(ytm.PREFIX) else None
        if not t or self.cached(t["vid"]) or t["vid"] in self._inflight:
            return
        vid = t["vid"]
        self._inflight.add(vid)
        dlp = self.win.yt.dlp

        def work():
            try:
                self._streams[vid] = (time.time(), dlp.resolve_audio(self.audio_id(t)))
                _log(f"{vid}: next song ready in advance")
            except Exception as e:
                _log(f"{vid}: couldn’t look ahead: {e}")
            finally:
                self._inflight.discard(vid)
        threading.Thread(target=work, daemon=True).start()

    def address(self, info: dict) -> str:
        proxy = self.win.yt.proxy
        if info.get("file"):
            return proxy.add_file(info["file"], info.get("size", 0), info.get("proc"))
        return proxy.add(info["url"], info.get("headers"), buffered=True)
