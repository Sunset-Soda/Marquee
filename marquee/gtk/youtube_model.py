"""The YouTube page's data and background work. The same core as the Qt version (core/youtube.py); this file only does what the
Qt controller does with signals and slots, using the GLib main loop instead."""
from __future__ import annotations

import sys
import threading
from types import SimpleNamespace

from gi.repository import GLib

from ..core import youtube as yt
from ..core.streamproxy import StreamProxy


def _log(msg: str) -> None:
    print(f"marquee: youtube: {msg}", file=sys.stderr, flush=True)


class YoutubeModel:
    """Lists (subscriptions feed, recommended, search, channel, your playlists), history, and getting a video ready to play.
    `listeners` are called on the UI thread whenever anything changed."""

    def __init__(self, win):
        self.win = win
        self.store = yt.Store()
        self.dlp = yt.YtDlp(browser=self.store.browser)
        self.dlp.progress = lambda text: GLib.idle_add(self._note_text, text)
        self.proxy = StreamProxy()
        self.listeners: list = []
        self.feed: list[dict] = self.store.load_feed()
        self.recs: list[dict] = []
        self.results: list[dict] = []
        self.channel: dict = {}
        self.playlist: dict = {}                      # an opened playlist of your own: {id, title, videos}
        self._resume: dict[str, float] = {}           # where to carry on after a change of picture quality
        self.queue: list[str] = []                    # video ids that play one after another
        self.known: dict[str, dict] = {}
        self.note = ""
        self.error = ""
        self.busy: set[str] = set()
        self._latest: dict[str, int] = {}
        self._token = 0
        self.current_file = ""
        self._upgraded: dict[str, dict] = {}
        self._open_players: dict[str, object] = {}    # video id -> the player page showing it
        self._remember(self.feed)

    # ---- plumbing -----------------------------------------------------------------------------
    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    def _note_text(self, text: str) -> None:
        self.note = text
        self.changed()

    def _remember(self, vids) -> None:
        for v in vids:
            if isinstance(v, dict) and "id" in v:
                self.known[v["id"]] = v

    def job(self, key: str, fn, done, replace: bool = False) -> None:
        """Run fn off the UI thread, then done(result) on it. With replace, a newer request wins and the older answer is dropped."""
        if key in self.busy and not replace:
            return
        self.busy.add(key)
        self._token += 1
        token = self._latest[key] = self._token
        self.error = ""
        self.changed()

        def work():
            try:
                data = fn()
            except Exception as e:                    # yt-dlp or the network: say so on the page
                if self._latest.get(key) == token:
                    GLib.idle_add(self._failed, key, str(e) or e.__class__.__name__)
                return
            if self._latest.get(key) == token:
                GLib.idle_add(self._finished, key, data, done)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, key: str, data, done) -> None:
        self.busy.discard(key)
        self.note = ""
        if isinstance(data, list):
            self._remember(data)
        elif isinstance(data, dict) and isinstance(data.get("videos"), list):
            self._remember(data["videos"])
        try:
            done(data)
        except Exception:                             # say so instead of silently doing nothing
            import traceback
            _log(f"{key}: failed after loading:\n{traceback.format_exc()}")
            self.error = "Couldn’t open that video (see the terminal for details)."
        self.changed()

    def _failed(self, key: str, msg: str) -> None:
        _log(f"{key}: {msg}")
        self.busy.discard(key)
        self.note, self.error = "", msg
        self.changed()

    # ---- what is shown -------------------------------------------------------------------------
    @property
    def available(self) -> bool:
        return bool(yt.find_ytdlp())

    @property
    def subs(self) -> list[dict]:
        return list(self.store.subs)

    @property
    def history(self) -> list[dict]:
        return list(self.store.history)

    def my_lists(self) -> list[dict]:
        out = []
        for x in self.store.lists:
            first = next((v.get("thumb") for v in x["videos"] if v.get("thumb")), "")
            out.append({"id": x["id"], "title": x["title"], "count": len(x["videos"]), "thumb": first})
        return out

    def progress_of(self, vid: str) -> float:
        p = self.store.positions.get(vid)
        return min(1.0, p["pos"] / p["dur"]) if p and p.get("dur") else 0.0

    @staticmethod
    def dress(v: dict) -> dict:
        """The texts shown under a video."""
        dur = "LIVE" if v.get("live") else (yt.clock(v["dur"]) if v.get("dur") else "")
        views = (yt.short_count(v["views"]) + " views") if v.get("views") else ""
        return {"dur": dur, "meta": " · ".join(x for x in (views, yt.ago(v.get("published", 0), None)) if x)}

    # ---- loading lists ------------------------------------------------------------------------------
    def refresh_feed(self) -> None:
        subs, old = list(self.store.subs), list(self.feed)
        if not subs:
            return

        def work():
            errors: list = []
            failed: list = []
            feed = yt.subscription_feed(subs, errors=errors, failed=failed)
            if errors:
                _log(f"feed: {len(errors)} of {len(subs)} channels failed, e.g. {errors[0]}")
            if failed:                                # YouTube's feed addresses sometimes answer 404 for everyone: ask yt-dlp instead
                from concurrent.futures import ThreadPoolExecutor

                def one(sub):
                    try:
                        return self.dlp.channel(sub["id"], n=6)["videos"]
                    except Exception:
                        return []
                with ThreadPoolExecutor(max_workers=6) as pool:
                    extra = [v for v in pool.map(one, failed) if v]
                if extra:
                    have = {v["id"] for v in feed}
                    feed = feed + [v for v in yt.interleave(extra) if v["id"] not in have]
            if not feed and old:
                return old                              # offline or blocked: keep what we had
            if not feed and errors:
                raise RuntimeError(f"Couldn’t load channel feeds ({errors[0]})")
            return feed

        def done(feed):
            self.feed = feed
            self.store.save_feed(feed)
        self.job("feed", work, done)
        self.fetch_avatars()

    def fetch_avatars(self) -> None:
        """Channel pictures aren't in Takeout or the feeds, so read them off each channel's page once."""
        need = [s["id"] for s in self.store.subs if not s.get("thumb")]
        if not need:
            return

        def work():
            from concurrent.futures import ThreadPoolExecutor

            def one(cid):
                try:
                    return cid, yt.fetch_avatar(cid)
                except Exception:
                    return cid, ""
            with ThreadPoolExecutor(max_workers=6) as pool:
                return {cid: url for cid, url in pool.map(one, need) if url}

        def done(found):
            for cid, url in found.items():
                self.store.set_thumb(cid, url)
        self.job("avatars", work, done)

    def refresh_recommended(self) -> None:
        if self.store.browser:
            self.job("recs", self.dlp.recommended, lambda d: setattr(self, "recs", d))

    def search(self, query: str) -> None:
        query = query.strip()
        if not query:
            return
        self.results = []
        self.job("search", lambda: self.dlp.search(query), lambda d: setattr(self, "results", d), replace=True)

    def search_live(self, query: str) -> None:
        """Streams that are live now (the Live choice in the search box)."""
        self.results = []
        self.job("search", lambda: self.dlp.search_live(query.strip() or "live"), lambda d: setattr(self, "results", d), replace=True)

    def open_url(self, text: str) -> bool:
        """A pasted YouTube address: play the video or open the channel. False if it isn't one."""
        kind, ident = yt.parse_url(text)
        if kind == "video":
            self.play(ident)
        elif kind == "channel":
            if ident.startswith("UC"):
                self.open_channel(ident, "")
            else:
                self.job("chanurl", lambda: self.dlp.resolve_channel(ident), lambda d: self.open_channel(d["id"], d["name"]), replace=True)
        else:
            return False
        return True

    def open_channel(self, cid: str, name: str) -> None:
        self.channel = {"id": cid, "name": name, "videos": []}
        self.playlist = {}
        self.changed()

        def work():
            d = self.dlp.channel(cid)
            d["id"] = cid
            d["name"] = d["name"] or name
            return d
        self.job("channel", work, lambda d: setattr(self, "channel", d), replace=True)

    def close_channel(self) -> None:
        self.channel = {}
        self.changed()

    # ---- subscriptions ------------------------------------------------------------------------------
    def subscribe(self, cid: str, name: str, thumb: str = "") -> None:
        self.store.subscribe(cid, name, thumb)
        self.changed()
        self.refresh_feed()

    def unsubscribe(self, cid: str) -> None:
        self.store.unsubscribe(cid)
        self.feed = [v for v in self.feed if v.get("channelId") != cid]
        self.changed()

    def import_takeout(self, path: str) -> tuple[int, int] | None:
        """Subscribe to every channel in a Google Takeout subscriptions.csv. Returns (added, already subscribed), None if unreadable."""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                rows = yt.parse_takeout(f.read())
        except OSError as e:
            self.error = f"Couldn’t read that file: {e}"
            self.changed()
            return None
        new = [r for r in rows if not self.store.subscribed(r[0])]
        for cid, name in new:
            self.store.subscribe(cid, name)
        self.error = "" if rows else "No channels found. Pick the subscriptions.csv from your Takeout export."
        self.changed()
        if new:
            self.refresh_feed()
        return len(new), len(rows) - len(new)

    def clear_history(self) -> None:
        self.store.clear_history()
        self.changed()

    # ---- your own playlists --------------------------------------------------------------------------
    def create_list(self, title: str) -> str:
        lid = self.store.create_list(title)
        self.changed()
        return lid

    def open_my_list(self, lid: str) -> None:
        x = self.store.list_by_id(lid)
        if x:
            self.playlist = {"id": lid, "title": x["title"], "videos": list(x["videos"])}
            self.changed()

    def close_list(self) -> None:
        self.playlist = {}
        self.changed()

    def _show_my(self) -> None:
        if not self.playlist:
            return
        x = self.store.list_by_id(self.playlist["id"])
        self.playlist = {"id": x["id"], "title": x["title"], "videos": list(x["videos"])} if x else {}

    def rename_list(self, lid: str, title: str) -> None:
        self.store.rename_list(lid, title)
        self._show_my()
        self.changed()

    def delete_list(self, lid: str) -> None:
        self.store.delete_list(lid)
        if self.playlist.get("id") == lid:
            self.playlist = {}
        self.changed()

    def add_to_list(self, lid: str, video: dict) -> bool:
        ok = self.store.add_to_list(lid, dict(video))
        self._show_my()
        self.changed()
        return ok

    def remove_from_list(self, lid: str, vid: str) -> None:
        self.store.remove_from_list(lid, vid)
        self._show_my()
        self.changed()

    def lists_with(self, vid: str) -> list[str]:
        return self.store.lists_with(vid)

    # ---- playing --------------------------------------------------------------------------------------
    def play(self, video_id: str, queue: list[str] | None = None, then=None) -> None:
        """Look up the stream for a video. `then(item)` gets what the player needs (by default the player page opens)."""
        if queue is not None:
            self.queue = list(queue)
        _log(f"play {video_id}")
        quality, speed = self.store.quality, self.store.speed
        self.dlp.keep = self.store.keep_count
        self.dlp.fallback.pop(video_id, None)
        fast = self.store.fast
        self.job(f"play:{video_id}", lambda: self.dlp.resolve(
            video_id, quality=quality, speed=speed, fast=fast,
            on_upgrade=lambda up: GLib.idle_add(self._start_upgrade, video_id, up)),
            lambda info: self._ready(info, then))

    def _address(self, info: dict) -> str:
        if info.get("file"):
            return self.proxy.add_file(info["file"], info.get("size", 0), info.get("proc"))
        return self.proxy.add(info["url"], info.get("headers"), buffered=True)

    def _ready(self, info: dict, then) -> None:
        vid = info["id"]
        if info.get("speed"):
            old = self.store.speed
            self.store.set_speed(0.5 * old + 0.5 * info["speed"] if old else info["speed"])
        self.current_file = info.get("file", "")
        yt.set_playing(self.current_file)
        known = self.known.get(vid, {})
        row = dict(known) if known else {"id": vid}
        row.update({"id": vid, "title": info["title"] or row.get("title", ""), "channel": info["channel"] or row.get("channel", ""),
                    "thumb": row.get("thumb") or info["thumb"], "dur": info["dur"] or row.get("dur", 0)})
        pos = self._resume.pop(vid, None)
        pos = self.store.resume_at(vid) if pos is None else pos
        item = self.make_item(info, pos)
        self.store.watched(row)
        why = self.dlp.fallback.pop(vid, "")
        if why:
            self.win.toast(why[0].upper() + why[1:])
        up = info.get("upgrade")
        if up:
            self._start_upgrade(vid, up)
        (then or self.win.play_video)(item)

    def make_item(self, info: dict, pos: float):
        vid = info["id"]
        if info.get("live"):
            # a live stream is kept on disk while it plays (core/streamproxy.py Dvr), so it can be paused, rewound and sent back to live
            base = self.proxy.add_live(info["url"], info.get("headers"), refresh=lambda: self._live_address(vid))
            uri = self.proxy.dvr(base)
            return SimpleNamespace(id=f"yt:{vid}", video_id=vid, title=info["title"] or self.known.get(vid, {}).get("title", ""),
                                   sub=info["channel"], path="", uri=uri, pos=0.0, resumable=False, exists=True, res=info.get("res", 360),
                                   dur=0, live=False, ytlive=True, dvr=self.proxy.dvr_status(uri) is not None)
        return SimpleNamespace(id=f"yt:{vid}", video_id=vid, title=info["title"] or self.known.get(vid, {}).get("title", ""),
                               sub=info["channel"], path="", uri=self._address(info), pos=pos, resumable=pos > 10,
                               exists=True, res=info.get("res", 360), dur=info.get("dur", 0), channel=info["channel"],
                               captions=info.get("captions", []), levels=info.get("levels", []), desc=info.get("desc", ""),
                               chapters=info.get("chapters", []), views=info.get("views", 0), uploaded=info.get("uploaded", ""))

    # ---- live streams: the recording's state, going back to the beginning, starting again --------------------
    def dvr_status(self, item) -> dict:
        """{oldest, live, viewerStart, alive} for a live stream that is being recorded, in seconds from the start of the recording."""
        return self.proxy.dvr_status(getattr(item, "uri", "")) or {}

    def _live_address(self, video_id: str):
        """A fresh playlist address for a live stream that is playing (YouTube stops honouring one after about a dozen pieces)."""
        good = getattr(self, "_live_client", "") or self.dlp._client.replace("+login", "")
        info = None
        if good:                                            # the way that worked a moment ago, with nothing else tried first
            try:
                info = self.dlp.resolve(video_id, quality="auto", fast=False, uncapped=True, clients=[good])
            except Exception:
                info = None
        if info is None:
            info = self.dlp.resolve(video_id, quality="auto", fast=False, uncapped=True)
        self._live_client = self.dlp._client.replace("+login", "")
        return info["url"], info.get("headers")

    def _numbered_pieces(self, video_id: str) -> str:
        """The local address of a running live stream's numbered pieces (reaching its true beginning), or "" when YouTube does not offer them."""
        from ..core import dashstart
        from ..core.streamproxy import retime_enabled
        from ..core.youtube import js_runtime_args
        if not retime_enabled():
            return ""
        exe = self.dlp.exe
        try:
            v, a, h = dashstart.resolve(exe, video_id, js_runtime_args())
        except Exception as e:
            _log(f"history {video_id}: no numbered pieces ({e})")
            return ""
        _log(f"history {video_id}: numbered pieces found")
        return self.proxy.add_dash(dashstart.DashSource(v, a, h, refresh=lambda: dashstart.resolve(exe, video_id, js_runtime_args())))

    def history_open(self, video_id: str, offset: float) -> None:
        """Play a live stream from `offset` seconds after the first piece YouTube still lists (0 = the very beginning of what it keeps).
        The player page gets history_ready(url, where it starts, how long the stretch is) or history_failed(message)."""
        def work():
            import urllib.request
            try:
                hist = self.__dict__.setdefault("_hist", {})
                numbered = hist.get(("n", video_id))
                if numbered is None:                        # first choice: the numbered pieces the website uses, back to the true beginning
                    numbered = hist[("n", video_id)] = self._numbered_pieces(video_id)
                if numbered:
                    try:
                        with urllib.request.urlopen(f"{numbered}/info", timeout=60) as r:
                            total = float(r.headers.get("X-Total-Seconds") or 0)
                        if total > 0:
                            at = max(0.0, min(offset, total))
                            url = self.proxy.passthrough(f"{numbered}/dash?from={at:.1f}")
                            _log(f"history {video_id}: opening {at:.0f}s into the {total / 60:.0f} minutes since the broadcast began")
                            GLib.idle_add(self._history_done, video_id, url, at, total)
                            return
                    except Exception as e:
                        _log(f"history {video_id}: numbered pieces failed ({e}); using the playlist instead")
                        hist[("n", video_id)] = False
                local = hist.get(video_id)
                if not local:
                    url, headers = self._live_address(video_id)
                    local = hist[video_id] = self.proxy.add_live(url, headers, refresh=lambda: self._live_address(video_id))
                with urllib.request.urlopen(f"{local}?from={max(0.0, offset):.1f}", timeout=30) as r:
                    total = float(r.headers.get("X-Total-Seconds") or 0)
                if total <= 0:
                    raise RuntimeError("YouTube listed no earlier part of this stream")
                url = self.proxy.passthrough(f"{local}?from={max(0.0, offset):.1f}")
                _log(f"history {video_id}: opening {offset:.0f}s into the {total / 60:.0f} minutes YouTube lists of this stream")
                GLib.idle_add(self._history_done, video_id, url, max(0.0, min(offset, total)), total)
            except Exception as e:
                _log(f"history: could not open the earlier part of {video_id}: {e}")
                GLib.idle_add(self._history_done, video_id, "", 0.0, 0.0)
        threading.Thread(target=work, daemon=True).start()

    def _history_done(self, video_id: str, url: str, at: float, total: float) -> bool:
        page = self._open_players.get(video_id)
        if page is not None:
            if url:
                page.history_ready(url, at, total)
            else:
                page.history_failed("Could not open the earlier part of this broadcast.")
        return False

    def reopen(self, page, quality: str) -> None:
        """Play the same video again at another quality, from where you were."""
        vid = page.item.video_id
        self.store.set_quality(quality)
        self._resume[vid] = max(0.0, page.position)
        self.play(vid, then=page.load)

    def reopen_live(self, page) -> None:
        """Ask YouTube for a fresh address every time: reloading the old one can be refused (HTTP 403) and then nothing plays."""
        self.play(page.item.video_id, then=page.load)

    # a 360p start, then the bigger picture downloads behind it and the player switches over
    def _start_upgrade(self, vid: str, up: dict) -> None:
        res, meta = up["res"], up["meta"]

        def work():
            import time
            for attempt in range(3):
                try:
                    return self.dlp.fetch_dash(vid, meta, res)
                except Exception as e:                 # YouTube sometimes answers 403 right as the video opens: wait and go again
                    _log(f"upgrade to {res}p failed: {e}" + (f"; trying again in {4 * (attempt + 1)}s" if attempt < 2 else ""))
                    if attempt < 2:
                        time.sleep(4 * (attempt + 1))
            return None
        self.job(f"up:{vid}", work, lambda data: self._upgrade_done(vid, data))

    def _upgrade_done(self, vid: str, data) -> None:
        if not data:
            return
        self.current_file = data.get("file", self.current_file)
        yt.set_playing(self.current_file)
        player = self._open_players.get(vid)
        if player is not None:
            player.swap_source(self.make_item(data, 0.0))

    def register_player(self, vid: str, page) -> None:
        self._open_players = {k: v for k, v in self._open_players.items() if v is not page}
        self._open_players[vid] = page

    def release_player(self, page) -> None:
        self._open_players = {k: v for k, v in self._open_players.items() if v is not page}

    def save_position(self, item, pos: float, dur: float) -> None:
        """Called by the player: where you are in a video (pos 0 after the end means watched all the way: forget the spot)."""
        vid = getattr(item, "video_id", "")
        if not vid:
            return
        if pos <= 0:
            self.store.forget(vid)
        else:
            self.store.set_position(vid, pos, dur)
        self.changed()

    def step(self, page, delta: int) -> bool:
        """Next or previous video of the queue (a playlist). False when there is none."""
        vid = getattr(page.item, "video_id", "")
        if vid not in self.queue:
            return False
        at = self.queue.index(vid) + delta
        if not 0 <= at < len(self.queue):
            return False
        self.play(self.queue[at], then=page.load)
        return True

    def quit(self) -> None:
        if self.store.cache == "exit":
            yt.clear_cache()
