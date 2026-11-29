"""YouTube for the Qt screens: runs yt-dlp and the RSS feeds off the UI thread and answers the QML page. See core/youtube.py."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..core import youtube as yt
from ..core.streamproxy import StreamProxy


def _log(msg: str) -> None:
    print(f"marquee: youtube: {msg}", flush=True)


class YoutubeController(QObject):
    changed = Signal()
    _progress = Signal(str)
    imported = Signal(int, int)         # channels added, channels already subscribed
    ready = Signal(str)                 # a video's stream address is known: play "yt:<id>"
    historyReady = Signal(str, str, float, float)   # video id, an address playing the earlier part from `offset`, how many seconds that stretch covers
    historyFailed = Signal(str, str)
    shortReady = Signal(str)            # the same for a Short, which plays inside the Shorts page instead
    shortFailed = Signal(str, str)      # a Short's id and why it could not be opened
    _done = Signal(str, object)
    _failed = Signal(str, str)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self._c = controller
        controller.yt_info = {}
        controller.yt_save = self._save_position
        controller.yt_neighbor = self._neighbor
        self._beginUpgrade.connect(self._start_upgrade)
        self._current_file = ""
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication.instance()
        if app:
            app.aboutToQuit.connect(self._on_quit)
        self._store = yt.Store()
        self._dlp = yt.YtDlp(browser=self._store.browser)
        self._feed: list[dict] = self._store.load_feed()
        self._proxy = StreamProxy()
        self._recs: list[dict] = []
        self._results: list[dict] = []
        self._chan_results: list[dict] = []
        self._channel: dict = {}
        self._playlists: list[dict] = []
        self._pl_results: list[dict] = []
        self._playlist: dict = {}
        self._queue: list[str] = []                 # video ids that play one after another (a playlist)
        self._queue_info: list[dict] = []           # the same videos with their titles and pictures, for the list beside the player
        self._queue_title = ""
        self._quality_once: dict[str, str] = {}     # video id -> a size to open it at this once (without changing your setting)
        self._queue_pid = ""                        # which playlist is playing ("my:<id>" for one of your own)
        self._queue_open = False                    # the playlist panel beside the picture is showing (kept here: the player page is rebuilt now and then)
        self._known: dict[str, dict] = {}
        self._shorts: set[str] = set()              # ids being opened for the Shorts page (waiting or running)
        self._short_run: set[str] = set()           # ... the ones being fetched right now
        self._short_queue: list[tuple[str, dict]] = []   # ... and those waiting for a turn
        self._short_files: dict[str, str] = {}      # the file each fetched Short plays from
        self._busy: set[str] = set()
        self._latest: dict[str, int] = {}
        self._error = ""
        self._done.connect(self._on_done)
        self._note = ""
        self._resume: dict[str, float] = {}
        self._upgrade_res: dict[str, int] = {}
        self._upgraded: dict[str, dict] = {}
        self._comments: dict[str, dict] = {}        # video id -> {"state": loading|done|error, "items": [...], "error": str}
        self._comments_for = ""
        self._cap = None                            # the Timeline of the caption track being shown
        self._cap_for, self._cap_sel = "", ""
        self._progress.connect(self._on_progress)
        self._dlp.progress = self._progress.emit
        self._failed.connect(self._on_failed)

    # ---- background work -----------------------------------------------------------
    def _job(self, key: str, fn, replace: bool = False):
        """Run fn off the UI thread. With replace, a newer request wins and the older one's answer is dropped."""
        if key in self._busy and not replace:
            return
        self._busy.add(key)
        self._token = getattr(self, "_token", 0) + 1
        token = self._latest[key] = self._token
        self._error = ""
        self.changed.emit()

        def work():
            try:
                data = fn()
            except Exception as e:  # yt-dlp or the network: say so on the page
                if self._latest.get(key) == token:
                    self._failed.emit(key, str(e) or e.__class__.__name__)
                return
            if self._latest.get(key) == token:
                self._done.emit(key, data)
        threading.Thread(target=work, daemon=True).start()

    def _remember(self, vids):
        for v in vids:
            self._known[v["id"]] = v

    def _on_done(self, key: str, data):
        self._busy.discard(key)
        self._note = ""
        if key == "feed":
            self._feed = data
            self._store.save_feed(data)
        elif key == "avatars":
            for cid, url in data.items():
                self._store.set_thumb(cid, url)
            data = []
        elif key == "recs":
            self._recs = data
        elif key == "search":
            self._results = data
        elif key == "channels":
            self._chan_results = data
        elif key == "channel":
            self._channel = data
            data = data["videos"]
        elif key == "chanurl":
            self.openChannel(data["id"], data["name"])
            data = []
        elif key == "plsearch":
            self._pl_results = data
            data = []
        elif key == "playlists":
            self._playlists = data
            data = []
        elif key == "playlist":
            self._playlist = data
            data = data["videos"]
        elif key.startswith("up:"):
            if data:
                self._upgraded[key[3:]] = data
                self.upgradeReady.emit(key[3:])
            data = []
        elif key.startswith("play:"):
            self._finish_play(data)
            data = []
        elif key.startswith("comments:"):
            self._comments[key[9:]] = {"state": "done", "items": data, "error": ""}
            data = []
        elif key.startswith("cap:"):
            _, vid, track = key.split(":", 2)
            if (vid, track) == (self._cap_for, self._cap_sel):
                from ..core import subtitles
                self._cap = subtitles.Timeline(data)
                _log(f"captions: showing {len(data)} lines for {vid} from {track}")
                self.captionReady.emit(vid, track)
            data = []
        if isinstance(data, list):
            self._remember([v for v in data if isinstance(v, dict) and "title" in v and "dur" in v])
        self.changed.emit()

    def _on_progress(self, text: str):
        self._note = text
        self.changed.emit()

    def _on_failed(self, key: str, msg: str):
        _log(f"{key}: {msg}")
        if key.startswith("cap:"):
            self._busy.discard(key)
            _, vid, track = key.split(":", 2)
            if (vid, track) == (self._cap_for, self._cap_sel):
                self._cap, self._cap_sel = None, ""
                self.captionChanged.emit()
                self.captionFailed.emit(vid, msg)
            return
        if key.startswith("comments:"):                 # not an error for the page: just say so in the comments panel
            self._busy.discard(key)
            self._comments[key[9:]] = {"state": "error", "items": [], "error": msg}
            self.changed.emit()
            return
        if key.startswith("play:") and key[5:] in self._shorts:
            self._shorts.discard(key[5:])
            self._short_run.discard(key[5:])
            self._busy.discard(key)
            self.shortFailed.emit(key[5:], msg)
            self._pump_shorts()
            return
        self._note = ""
        self._busy.discard(key)
        self._error = msg
        self.changed.emit()

    # ---- what the page shows ---------------------------------------------------------
    def _dress(self, vids):
        now = None
        out = []
        for v in vids:
            r = dict(v)
            r["durText"] = "LIVE" if v.get("live") else (yt.clock(v["dur"]) if v.get("dur") else "")
            r["viewsText"] = (yt.short_count(v["views"]) + " views") if v.get("views") else ""
            r["agoText"] = yt.ago(v.get("published", 0), now)
            out.append(r)
        return out

    positionsChanged = Signal()
    _beginUpgrade = Signal(str, object)   # from the lookup thread: start the bigger download at once
    captionChanged = Signal()           # which caption track is on (or that it was turned off)
    captionReady = Signal(str, str)     # video id, track id: this caption track is loaded and showing
    captionFailed = Signal(str, str)    # video id, why not
    upgradeReady = Signal(str)          # the bigger picture for this video has finished downloading

    def _on_quit(self):
        if self._store.cache == "exit":
            yt.clear_cache()

    @Property(bool, notify=changed)
    def listMode(self):
        return self._store.list_mode

    @Property(bool, notify=changed)
    def coverWatched(self):
        return self._store.cover_watched

    @Slot(bool)
    def setCoverWatched(self, on: bool):
        self._store.set_cover_watched(on)
        self.changed.emit()

    @Property("QVariantMap", notify=changed)
    def watchedIds(self):
        """The videos you have played (your history), by id, so their thumbnails can be marked."""
        return self._store.watched_ids()

    @Slot(bool)
    def setListMode(self, on: bool):
        self._store.set_list_mode(on)
        self.changed.emit()

    @Property(str, notify=changed)
    def cacheMode(self):
        return self._store.cache

    @Slot(str)
    def setCacheMode(self, mode: str):
        self._store.set_cache(mode)
        self.changed.emit()

    @Property(str, notify=changed)
    def cacheText(self):
        b = yt.cache_size()
        return "empty" if b < 1_000_000 else (f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{b / 1e6:.0f} MB")

    @Slot()
    def clearCache(self):
        """Delete saved videos, but not the one that is playing."""
        yt.clear_cache(keep=self._current_file)
        self.changed.emit()

    @Property(bool, notify=changed)
    def fastStart(self):
        return self._store.fast

    @Slot(bool)
    def setFastStart(self, on: bool):
        self._store.set_fast(on)
        self.changed.emit()

    @Property(str, notify=changed)
    def upgrading(self):
        """"<video id>:<size>" while a bigger picture downloads behind the one that is playing."""
        return next((k[3:] for k in self._busy if k.startswith("up:")), "")

    def _start_upgrade(self, vid: str, up: dict):
        res, meta = up["res"], up["meta"]
        self._upgrade_res[vid] = res

        def work():
            # YouTube sometimes answers 403 to a download that starts right as the video is opened; a short wait and another go fixes it
            import time
            for attempt in range(3):
                try:
                    return self._dlp.fetch_dash(vid, meta, res)
                except Exception as e:
                    _log(f"upgrade to {res}p failed: {e}" + (f"; trying again in {4 * (attempt + 1)}s" if attempt < 2 else ""))
                    if attempt < 2:
                        time.sleep(4 * (attempt + 1))
            return None
        self._job(f"up:{vid}", work)

    @Slot(str, float)
    def applyUpgrade(self, vid: str, seconds: float):
        """Switch the playing video to the bigger picture that has arrived, from where you are."""
        info = self._upgraded.pop(vid, None)
        if info:
            info.pop("upgrade", None)
            self._resume[vid] = max(0.0, seconds)
            self._finish_play(info)

    @Property("QVariantMap", notify=changed)
    def upgradeInfo(self):
        """{id, note} for the bigger picture being fetched, or {}."""
        k = self.upgrading
        return {"id": k, "note": self._note} if k else {}

    def _save_position(self, vid: str, pos: float, dur: float):
        if (self._c.yt_info.get(f"yt:{vid}") or {}).get("isLive"):
            return
        if dur < 0:
            self._store.forget(vid)
        else:
            self._store.set_position(vid, pos, dur)
        self.positionsChanged.emit()

    @Property("QVariantMap", notify=positionsChanged)
    def positions(self):
        """video id -> fraction watched (0..1), for the progress bar on a video's card."""
        return {k: min(1.0, v["pos"] / v["dur"]) for k, v in self._store.positions.items() if v.get("dur")}

    @Slot(str)
    def copy(self, text: str):
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.clipboard().setText(text)

    @Slot()
    def recheck(self):
        self.changed.emit()

    @Property(bool, notify=changed)
    def available(self):
        return bool(yt.find_ytdlp())

    @Property("QVariantList", notify=changed)
    def subs(self):
        return self._store.subs

    @Property("QVariantList", notify=changed)
    def feed(self):
        return self._dress(self._feed)

    @Property("QVariantList", notify=changed)
    def recommended(self):
        return self._dress(self._recs)

    @Property("QVariantList", notify=changed)
    def results(self):
        return self._dress(self._results)

    @Property("QVariantList", notify=changed)
    def channelResults(self):
        return [dict(c, subbed=self._store.subscribed(c["id"])) for c in self._chan_results]

    @Property("QVariantList", notify=changed)
    def playlistResults(self):
        return self._pl_results

    @Property("QVariantList", notify=changed)
    def playlists(self):
        return self._playlists

    @Property("QVariantMap", notify=changed)
    def playlist(self):
        if not self._playlist:
            return {}
        return {"id": self._playlist["id"], "title": self._playlist.get("title", ""), "videos": self._dress(self._playlist.get("videos", []))}

    @Property(bool, notify=changed)
    def busyPlaylists(self):
        return "playlists" in self._busy

    @Property(bool, notify=changed)
    def busyPlaylist(self):
        return "playlist" in self._busy

    @Property("QVariantMap", notify=changed)
    def channel(self):
        if not self._channel:
            return {}
        return {"id": self._channel["id"], "name": self._channel.get("name", ""), "videos": self._dress(self._channel.get("videos", [])),
                "subbed": self._store.subscribed(self._channel["id"])}

    @Property("QVariantList", notify=changed)
    def history(self):
        return self._dress(self._store.history)

    @Property(str, notify=changed)
    def error(self):
        return self._error

    @Property(bool, notify=changed)
    def busyFeed(self):
        return "feed" in self._busy

    @Property(bool, notify=changed)
    def busyRecs(self):
        return "recs" in self._busy

    @Property(bool, notify=changed)
    def busySearch(self):
        return "search" in self._busy or "channels" in self._busy or "plsearch" in self._busy

    @Property(bool, notify=changed)
    def busyChannel(self):
        return "channel" in self._busy

    @Property(str, notify=changed)
    def resolving(self):
        return next((k[5:] for k in self._busy if k.startswith("play:")), "")

    @Property(bool, notify=changed)
    def needsJs(self):
        return not yt.has_js_runtime()

    @Property(str, notify=changed)
    def note(self):
        return self._note

    @Property(str, notify=changed)
    def browser(self):
        return self._store.browser

    @Property("QVariantList", constant=True)
    def browsers(self):
        names = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "librewolf": "LibreWolf"}
        return [["", "Off (no account)"]] + [[b, names.get(b, b.capitalize())] for b in yt.BROWSERS]

    # ---- actions -----------------------------------------------------------------------
    @Slot()
    def refreshFeed(self):
        subs = list(self._store.subs)
        old = list(self._feed)

        def work():
            errors: list = []
            failed: list = []
            feed = yt.subscription_feed(subs, errors=errors, failed=failed)
            if errors:
                _log(f"feed: {len(errors)} of {len(subs)} channels failed, e.g. {errors[0]}")
            if failed:
                # YouTube's feed addresses sometimes answer 404 for everyone; ask yt-dlp for those channels' latest videos instead
                from concurrent.futures import ThreadPoolExecutor

                def one(sub):
                    try:
                        return self._dlp.channel(sub["id"], n=6)["videos"]
                    except Exception:
                        return []
                with ThreadPoolExecutor(max_workers=6) as pool:
                    extra = [v for v in pool.map(one, failed) if v]
                _log(f"feed: {len(extra)} of {len(failed)} failed channels loaded through yt-dlp")
                if extra:
                    have = {v["id"] for v in feed}
                    feed = feed + [v for v in yt.interleave(extra) if v["id"] not in have]
            if not feed and old:
                return old                              # offline or blocked: keep what we had
            if not feed and errors:
                raise RuntimeError(f"Couldn’t load channel feeds ({errors[0]})")
            return feed
        self._job("feed", work)
        self.fetchAvatars()

    @Slot()
    def fetchAvatars(self):
        """Channel pictures aren't in Takeout or the feeds, so read them off each channel's page once."""
        need = [s["id"] for s in self._store.subs if not s.get("thumb")]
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
        self._job("avatars", work)

    @Slot()
    def refreshRecommended(self):
        if self._store.browser:
            self._job("recs", self._dlp.recommended)

    @Slot(str, bool)
    def search(self, query: str, channels: bool):
        query = query.strip()
        if not query:
            return
        self._results, self._chan_results = [], []
        if channels:
            self._job("channels", lambda: self._dlp.search_channels(query), replace=True)
        else:
            self._pl_results = []
            self._job("search", lambda: self._dlp.search(query), replace=True)
            self._job("plsearch", lambda: self._dlp.search_playlists(query, 12), replace=True)     # playlists that match show above the videos

    @Slot(str, result=bool)
    def openUrl(self, text: str):
        """A pasted YouTube address: play the video, open the playlist or the channel. False if it isn't one."""
        kind, ident = yt.parse_url(text)
        if kind == "video":
            self.play(ident)
        elif kind == "playlist":
            self._queue = []
            self._queue_pid = ""
            self.openPlaylist(ident, "Playlist")
        elif kind == "channel":
            if ident.startswith("UC"):
                self.openChannel(ident, "")
            else:
                self._job("chanurl", lambda: self._dlp.resolve_channel(ident), replace=True)
        else:
            return False
        return True

    @Slot(str)
    def searchPlaylists(self, query: str):
        self._pl_results = []
        self._job("plsearch", lambda: self._dlp.search_playlists(query.strip()), replace=True)

    @Slot(str)
    def searchLive(self, query: str):
        self._job("search", lambda: self._dlp.search_live(query.strip() or "live"), replace=True)

    @Slot(str, str)
    def openChannel(self, cid: str, name: str):
        self._channel = {"id": cid, "name": name, "videos": []}
        self._playlists = []
        self._playlist = {}
        self.changed.emit()

        def work():
            d = self._dlp.channel(cid)
            d["id"] = cid
            d["name"] = d["name"] or name
            return d
        self._job("channel", work, replace=True)

    @Slot()
    def closeChannel(self):
        self._channel = {}
        self._playlists = []
        self._playlist = {}
        self.changed.emit()

    @Slot()
    def loadPlaylists(self):
        """The channel that is open: list its playlists (once)."""
        cid = self._channel.get("id")
        if not cid or self._playlists:
            return
        self._job("playlists", lambda: self._dlp.channel_playlists(cid), replace=True)

    @Slot(str, str)
    def openPlaylist(self, pid: str, title: str):
        self._playlist = {"id": pid, "title": title, "videos": []}
        self.changed.emit()

        def work():
            d = self._dlp.playlist(pid)
            d["id"] = pid
            d["title"] = d["title"] or title
            return d
        self._job("playlist", work, replace=True)

    @Slot()
    def closePlaylist(self):
        self._playlist = {}
        self.changed.emit()

    @Slot(str)
    def playInPlaylist(self, vid: str):
        """Play a video from the open playlist; the rest of the list follows it."""
        self._queue = [v["id"] for v in self._playlist.get("videos", [])]
        self._queue_info = list(self._playlist.get("videos", []))
        self._queue_title = self._playlist.get("title", "")
        self._queue_pid = self._playlist.get("id", "")
        self.play(vid)

    # ---- your own playlists (kept in youtube.json) ----
    @Property("QVariantList", notify=changed)
    def myLists(self):
        out = []
        for x in self._store.lists:
            first = next((v.get("thumb") for v in x["videos"] if v.get("thumb")), "")
            out.append({"id": x["id"], "title": x["title"], "count": len(x["videos"]), "thumb": first})
        return out

    def _show_my(self):
        """Keep an opened playlist of your own in step with what was just changed."""
        pid = self._playlist.get("id", "")
        if not pid.startswith("my:"):
            return
        x = self._store.list_by_id(pid[3:])
        if x is None:
            self._playlist = {}
        else:
            self._playlist = {"id": pid, "title": x["title"], "videos": list(x["videos"])}
        self._sync_queue(pid)

    def _sync_queue(self, pid: str):
        """If that playlist is the one playing, the list beside the picture follows the change (the video on screen stays)."""
        if self._queue_pid != pid:
            return
        x = self._store.list_by_id(pid[3:])
        if x is None:
            return
        self._queue = [v["id"] for v in x["videos"]]
        self._queue_info = list(x["videos"])
        self._queue_title = x["title"]

    @Slot(str)
    def openMyList(self, lid: str):
        x = self._store.list_by_id(lid)
        if x:
            self._playlist = {"id": "my:" + lid, "title": x["title"], "videos": list(x["videos"])}
            self.changed.emit()

    @Slot(str, result=str)
    def createList(self, title: str):
        lid = self._store.create_list(title)
        self.changed.emit()
        return lid

    @Slot(str, str)
    def renameList(self, lid: str, title: str):
        self._store.rename_list(lid, title)
        self._show_my()
        self.changed.emit()

    @Slot(str)
    def deleteList(self, lid: str):
        self._store.delete_list(lid)
        if self._playlist.get("id") == "my:" + lid:
            self._playlist = {}
        self.changed.emit()

    @Slot(str, "QVariantMap", result=bool)
    def addToList(self, lid: str, video):
        ok = self._store.add_to_list(lid, dict(video))
        self._show_my()
        self.changed.emit()
        return ok

    @Slot(str, str)
    def removeFromList(self, lid: str, vid: str):
        self._store.remove_from_list(lid, vid)
        self._show_my()
        self.changed.emit()

    @Slot(str, str, int)
    def moveInList(self, lid: str, vid: str, delta: int):
        self._store.move_in_list(lid, vid, delta)
        self._show_my()
        self.changed.emit()

    @Slot(str, result="QVariantList")
    def listsWith(self, vid: str):
        return self._store.lists_with(vid)

    @Slot(str)
    def playMyList(self, lid: str):
        x = self._store.list_by_id(lid)
        if x and x["videos"]:
            self.openMyList(lid)
            self.playInPlaylist(x["videos"][0]["id"])

    @Property("QVariant", notify=changed)
    def queue(self):
        """The playlist being played, for the list beside the picture: {title, videos}. Empty when no playlist is playing."""
        if not self._queue:
            return {"title": "", "videos": []}
        return {"title": self._queue_title, "videos": self._dress(self._queue_info)}

    @Property(bool, notify=changed)
    def queueOpen(self):
        return self._queue_open

    @Slot(bool)
    def setQueueOpen(self, on: bool):
        if on != self._queue_open:
            self._queue_open = on
            self.changed.emit()

    def _neighbor(self, vid: str, delta: int) -> str:
        try:
            i = self._queue.index(vid) + delta
        except ValueError:
            return ""
        return f"yt:{self._queue[i]}" if 0 <= i < len(self._queue) else ""

    @Slot(str, str, str)
    def subscribe(self, cid: str, name: str, thumb: str):
        self._store.subscribe(cid, name, thumb)
        self.changed.emit()
        self.refreshFeed()

    @Slot("QUrl")
    def importTakeout(self, url):
        """Subscribe to every channel in a Google Takeout subscriptions.csv."""
        try:
            path = url.toLocalFile() if hasattr(url, "toLocalFile") else str(url)
            with open(path, encoding="utf-8", errors="replace") as f:
                rows = yt.parse_takeout(f.read())
        except OSError as e:
            self._error = f"Couldn’t read that file: {e}"
            self.changed.emit()
            return
        new = [r for r in rows if not self._store.subscribed(r[0])]
        for cid, name in new:
            self._store.subscribe(cid, name)
        self._error = "" if rows else "No channels found. Pick the subscriptions.csv from your Takeout export."
        self.changed.emit()
        self.imported.emit(len(new), len(rows) - len(new))
        if new:
            self.refreshFeed()

    @Slot(str)
    def unsubscribe(self, cid: str):
        self._store.unsubscribe(cid)
        self._feed = [v for v in self._feed if v.get("channelId") != cid]
        self.changed.emit()

    @Slot()
    def clearHistory(self):
        self._store.clear_history()
        self.changed.emit()

    @Slot(str)
    def setBrowser(self, name: str):
        self._store.set_browser(name)
        self._dlp = yt.YtDlp(browser=self._store.browser)
        self._dlp.progress = self._progress.emit
        self._recs = []
        self.changed.emit()

    @Slot(str)
    def play(self, video_id: str, fast: bool = True):
        """Look up the stream for a video, then say it is ready."""
        quality, speed = self._quality_once.pop(video_id, None) or self._store.quality, self._store.speed
        self._dlp.keep = self._store.keep_count
        self._dlp.fallback.pop(video_id, None)
        fast = fast and self._store.fast
        self._job(f"play:{video_id}", lambda: self._dlp.resolve(
            video_id, quality=quality, speed=speed, fast=fast,
            on_upgrade=lambda up: self._beginUpgrade.emit(video_id, up)))

    SHORTS_AT_ONCE = 2                                  # Shorts fetched in the background at the same time
    SHORTS_KEEP = 8                                     # fetched Shorts kept on disk: the one playing, the last, and those coming

    @Slot(str, "QVariantMap")
    def playShort(self, video_id: str, known=None):
        """Get a Short's stream for the Shorts page, at the quality chosen for YouTube, right now; it says shortReady when done."""
        self._want_short(video_id, known or {}, now=True)

    @Slot(str, "QVariantMap")
    def prefetchShort(self, video_id: str, known=None):
        """Start getting a Short that is coming up, a couple at a time, so it is ready when you move on to it."""
        self._want_short(video_id, known or {}, now=False)

    @Slot()
    def dropShortQueue(self):
        """Forget the Shorts waiting their turn (you jumped somewhere else); those already being fetched carry on."""
        for vid, _ in self._short_queue:
            self._shorts.discard(vid)
        self._short_queue = []

    def _short_ready(self, video_id: str) -> bool:
        info = self._c.yt_info.get(f"yt:{video_id}")
        path = self._short_files.get(video_id, "")
        return bool(info) and (not path or Path(path).exists())

    def _want_short(self, video_id: str, known: dict, now: bool):
        if self._short_ready(video_id):
            if now:
                self.shortReady.emit(video_id)
            return
        self._c.yt_info.pop(f"yt:{video_id}", None)             # its file is gone: fetch it again
        if video_id in self._short_run:
            return                                              # already on its way; shortReady comes when it lands
        self._short_queue = [q for q in self._short_queue if q[0] != video_id]
        self._shorts.add(video_id)
        if now:
            self._start_short(video_id, known)
        else:
            self._short_queue.append((video_id, known))
            self._pump_shorts()

    def _pump_shorts(self):
        while self._short_queue and len(self._short_run) < self.SHORTS_AT_ONCE:
            vid, known = self._short_queue.pop(0)
            self._start_short(vid, known)

    def _start_short(self, video_id: str, known: dict):
        self._short_run.add(video_id)
        quality, speed = self._store.quality, self._store.speed
        self._dlp.keep = max(self._store.keep_count, self.SHORTS_KEEP)
        self._job(f"play:{video_id}", lambda: self._dlp.resolve_short(video_id, dict(known), quality=quality, speed=speed))

    @Slot(str, float)
    def recover(self, video_id: str, seconds: float):
        """The saved copy would not play: throw it away and fetch the video again from where you were."""
        dur = float((self._c.yt_info.get("yt:" + video_id) or {}).get("dur") or 0)
        gone = self._dlp.forget_saved(video_id, dur)
        _log(f"{video_id}: playback failed; " + (f"{gone} saved copy that was not whole deleted, fetching it again" if gone else "the saved copy is whole, so opening it again"))
        self._upgraded.pop(video_id, None)
        res = int((self._c.yt_info.get("yt:" + video_id) or {}).get("res") or 0)
        if res >= 480:
            self._quality_once[video_id] = str(res)        # come back at the size that was playing, not at 360p
        self._resume[video_id] = max(0.0, seconds)
        self.changed.emit()
        self.play(video_id, fast=False)

    @Slot(str, float, str)
    def reopen(self, video_id: str, seconds: float, quality: str):
        """Play the same video again at another quality, from where you were."""
        self._store.set_quality(quality)
        self._resume[video_id] = max(0.0, seconds)
        self.changed.emit()
        self.play(video_id, fast=False)

    @Slot(str)
    def setQuality(self, quality: str):
        self._store.set_quality(quality)
        self.changed.emit()

    @Property(str, notify=changed)
    def quality(self):
        return self._store.quality

    @Slot(str, str)
    def loadCaption(self, video_id: str, track_id: str):
        """Fetch and show one caption track ("s:en" made by the uploader, "a:en-orig" auto-generated). Says captionReady when it is up."""
        kind, _, lang = track_id.partition(":")
        self._cap_for, self._cap_sel, self._cap = video_id, track_id, None
        self._store.set_caption_lang(lang.split("-")[0])
        self.captionChanged.emit()
        self._job(f"cap:{video_id}:{track_id}", lambda: self._dlp.caption_cues(video_id, lang, kind == "a"))

    @Property(str, notify=captionChanged)
    def captionTrack(self):
        """The caption track that is on ("" = off). Kept here, not in the player page, because the page is rebuilt when the
        1080p picture or a new quality arrives."""
        return self._cap_sel

    @Property(str, notify=captionChanged)
    def captionVideo(self):
        return self._cap_for

    @Slot()
    def clearCaption(self):
        if self._cap_sel:
            _log(f"captions: turned off for {self._cap_for} (was {self._cap_sel})")
        self._cap, self._cap_sel = None, ""
        self.captionChanged.emit()

    @Slot(float, result=str)
    def captionAt(self, seconds: float) -> str:
        """What the caption says at this moment, as markup for the picture (empty when nothing is shown)."""
        if not self._cap or not self._cap_sel:
            return ""
        from ..core import subtitles
        return subtitles.to_markup(self._cap.at(seconds), "<br>")

    @Slot("QVariantList", result=str)
    def preferredCaption(self, tracks) -> str:
        """Which of a video's caption tracks to turn on: your last language (uploader's own first), else the first one."""
        tracks = [t for t in tracks or [] if isinstance(t, dict)]
        want = self._store.caption_lang
        pick = ([t for t in tracks if want and t["lang"].split("-")[0] == want and not t["auto"]]
                or [t for t in tracks if want and t["lang"].split("-")[0] == want] or tracks)
        return pick[0]["id"] if pick else ""

    @Slot(float, result=str)
    def countText(self, n: float) -> str:
        return yt.short_count(int(n))

    @Slot(float, result=str)
    def clockText(self, seconds: float) -> str:
        return yt.clock(seconds)

    @Slot(str)
    def loadComments(self, video_id: str):
        """Fetch the top comments of a video (once; asking again for the same video does nothing)."""
        self._comments_for = video_id
        if self._comments.get(video_id, {}).get("state") in ("loading", "done"):
            self.changed.emit()
            return
        self._comments[video_id] = {"state": "loading", "items": [], "error": ""}
        self.changed.emit()
        self._job(f"comments:{video_id}", lambda: self._dlp.comments(video_id))

    @Slot(str)
    def retryComments(self, video_id: str):
        self._comments.pop(video_id, None)
        self.loadComments(video_id)

    @Property("QVariantMap", notify=changed)
    def commentsData(self):
        """{id, state, items, error} for the video whose comments were asked for last."""
        c = self._comments.get(self._comments_for) or {"state": "", "items": [], "error": ""}
        return {"id": self._comments_for, **c}

    @Slot(str, result="QVariantMap")
    def dvrStatus(self, video_id: str):
        """For a live stream that is being recorded so it can be paused and rewound: {oldest, live, viewerStart, alive}, in seconds
        from the start of the recording. {} when it is not being recorded."""
        info = self._c.yt_info.get(f"yt:{video_id}") or {}
        return self._proxy.dvr_status(info.get("url", "")) or {}

    @Slot(str, float)
    def historyOpen(self, video_id: str, offset: float):
        """Play a live stream from `offset` seconds after the first piece YouTube still lists (0 = the very beginning of what it keeps).
        Answers with historyReady (the address, where it starts, how long the stretch is) or historyFailed. Nothing is recorded: the pieces
        are fetched from YouTube as they play, so any point in the stretch can be opened at once."""
        import sys
        import threading
        import urllib.request

        def work():
            try:
                hist = self.__dict__.setdefault("_hist", {})
                # first choice: the numbered pieces the website uses, which go back to the true beginning of the broadcast
                numbered = hist.get(("n", video_id))
                if numbered is None:
                    numbered = hist[("n", video_id)] = self._numbered_pieces(video_id)
                if numbered:
                    try:
                        with urllib.request.urlopen(f"{numbered}/info", timeout=60) as r:
                            total = float(r.headers.get("X-Total-Seconds") or 0)
                        if total > 0:
                            at = max(0.0, min(offset, total))
                            url = self._proxy.retimed(f"{numbered}/dash?from={at:.1f}")
                            print(f"[history] {video_id}: opening {at:.0f}s into the {total / 60:.0f} minutes since the broadcast began", file=sys.stderr, flush=True)
                            self.historyReady.emit(video_id, url, at, total)
                            return
                    except Exception as e:
                        print(f"[history] {video_id}: numbered pieces failed ({e}); using the playlist instead", file=sys.stderr, flush=True)
                        hist[("n", video_id)] = False
                local = hist.get(video_id)
                if not local:
                    url, headers = self._live_address(video_id)
                    local = hist[video_id] = self._proxy.add_live(url, headers, refresh=lambda: self._live_address(video_id))
                with urllib.request.urlopen(f"{local}?from={max(0.0, offset):.1f}", timeout=30) as r:
                    total = float(r.headers.get("X-Total-Seconds") or 0)
                if total <= 0:
                    raise RuntimeError("YouTube listed no earlier part of this stream")
                url = self._proxy.retimed(f"{local}?from={max(0.0, offset):.1f}")
                print(f"[history] {video_id}: opening {offset:.0f}s into the {total / 60:.0f} minutes YouTube lists of this stream", file=sys.stderr, flush=True)
                self.historyReady.emit(video_id, url, max(0.0, min(offset, total)), total)
            except Exception as e:
                print(f"[history] could not open the earlier part of {video_id}: {e}", file=sys.stderr, flush=True)
                self.historyFailed.emit(video_id, "Could not open the earlier part of this broadcast.")
        threading.Thread(target=work, daemon=True).start()

    def _numbered_pieces(self, video_id: str) -> str:
        """The local address of a running live stream's numbered pieces (reaching its true beginning), or "" when YouTube does not offer them."""
        import sys
        from ..core import dashstart
        from ..core.streamproxy import retime_enabled
        from ..core.youtube import js_runtime_args
        if not retime_enabled():
            return ""
        exe = self._dlp.exe
        try:
            v, a, h = dashstart.resolve(exe, video_id, js_runtime_args())
        except Exception as e:
            print(f"[history] {video_id}: no numbered pieces ({e})", file=sys.stderr, flush=True)
            return ""
        print(f"[history] {video_id}: numbered pieces found", file=sys.stderr, flush=True)
        return self._proxy.add_dash(dashstart.DashSource(v, a, h, refresh=lambda: dashstart.resolve(exe, video_id, js_runtime_args())))

    def _live_address(self, video_id: str):
        """A fresh playlist address for a live stream that is playing (YouTube stops honouring one after about a dozen pieces)."""
        good = getattr(self, "_live_client", "") or self._dlp._client.replace("+login", "")
        info = None
        if good:                                            # the way that worked a moment ago, with nothing else tried first
            try:
                info = self._dlp.resolve(video_id, quality="auto", fast=False, uncapped=True, clients=[good])
            except Exception:
                info = None
        if info is None:
            info = self._dlp.resolve(video_id, quality="auto", fast=False, uncapped=True)
        self._live_client = self._dlp._client.replace("+login", "")
        return info["url"], info.get("headers")

    def _finish_play(self, info: dict):
        vid = info["id"]
        if info.get("speed"):
            old = self._store.speed
            self._store.set_speed(0.5 * old + 0.5 * info["speed"] if old else info["speed"])
        known = self._known.get(vid, {})
        if vid not in self._shorts:
            self._current_file = info.get("file", "")
            yt.set_playing(self._current_file)
        else:
            self._short_files[vid] = info.get("file", "")
        up = info.get("upgrade")
        if up:
            self._start_upgrade(vid, up)
        self._c.yt_info[f"yt:{vid}"] = {
            "id": f"yt:{vid}", "title": info["title"] or known.get("title", ""), "sub": info["channel"] or known.get("channel", ""),
            "levels": [l["res"] for l in info.get("levels", []) if 360 <= l["res"] <= 1080], "res": info.get("res", 360),
            "quality": self._store.quality, "upgradeTo": (up or {}).get("res", 0), "media": "video", "url": (self._proxy.add_file(info["file"], info.get("size", 0), info.get("proc")) if info.get("file")
                    else self._proxy.dvr(self._proxy.add_live(info["url"], info.get("headers"), refresh=lambda: self._live_address(vid))) if info["live"] else self._proxy.add(info["url"], info.get("headers"))), "exists": True, "pos": self._resume.pop(vid, None) if vid in self._resume else (0.0 if info["live"] else self._store.resume_at(vid)), "dur": info["dur"], "subDelay": 0.0,
            "cover": info["thumb"], "icon": "video-x-generic", "yt": True, "isLive": info["live"], "dvr": False,
            "desc": info.get("desc", ""), "chapters": info.get("chapters", []), "captions": info.get("captions", []), "views": info.get("views", 0), "uploaded": info.get("uploaded", "")}
        made = self._c.yt_info[f"yt:{vid}"]
        made["dvr"] = bool(info["live"] and self._proxy.dvr_status(made["url"]) is not None)
        row = dict(known) if known else {"id": vid}
        row.update({"id": vid, "title": info["title"] or row.get("title", ""), "channel": info["channel"] or row.get("channel", ""),
                    "thumb": row.get("thumb") or info["thumb"], "dur": info["dur"] or row.get("dur", 0)})
        if vid in self._shorts:                         # opened by the Shorts page: it plays it itself, and history isn't touched
            self._shorts.discard(vid)
            self._short_run.discard(vid)
            self.shortReady.emit(vid)
            self._pump_shorts()
            return
        self._store.watched(row)
        why = self._dlp.fallback.pop(vid, "")
        if why:
            self._c.toast.emit(why[0].upper() + why[1:])
        self.ready.emit(f"yt:{vid}")
