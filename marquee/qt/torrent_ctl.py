"""The Torrents page: open a magnet link or a .torrent file of your own and play it while it downloads. See core/torrents.py."""
from __future__ import annotations

import sys
import threading
import time

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..core import torrents as tt


def _log(msg: str) -> None:
    print(f"marquee: torrents: {msg}", file=sys.stderr, flush=True)


class TorrentController(QObject):
    changed = Signal()
    ready = Signal(str)                 # the player can open this item id
    _failed = Signal(int, str)
    _found = Signal(int)
    _tick = Signal(int, object)

    def __init__(self, controller, youtube, parent=None):
        super().__init__(parent)
        self._c = controller
        self._yt = youtube                  # shares its local stream server
        self._engine = tt.Engine()
        self._token = 0
        self._phase = "idle"                # idle | metadata | choose | buffering | playing
        self._error = ""
        self._info: dict = {}
        self._opened = False
        self._files: list[dict] = []
        self._failed.connect(self._on_failed)
        self._found.connect(self._on_found)
        self._tick.connect(self._on_tick)

    # ---- what the page shows -----------------------------------------------------------------
    @Property(bool, constant=True)
    def available(self):
        return tt.available()

    @Property(str, constant=True)
    def hint(self):
        return tt.INSTALL_HINT

    @Property(str, notify=changed)
    def phase(self):
        return self._phase

    @Property(str, notify=changed)
    def error(self):
        return self._error

    @Property("QVariantMap", notify=changed)
    def info(self):
        return self._info

    @Property("QVariantList", notify=changed)
    def files(self):
        return self._files

    @Property(str, notify=changed)
    def playing(self):
        t = self._engine.current
        return t.current.name.rsplit("/", 1)[-1] if t and t.current else ""

    # ---- opening -----------------------------------------------------------------------------
    @Slot(str)
    def open(self, text: str):
        """A magnet link, or the path of a .torrent file."""
        text = (text or "").strip()
        if not text:
            return
        self._token += 1
        token = self._token
        self._error, self._info, self._phase, self._files = "", {}, "metadata", []
        self.changed.emit()

        def work():
            try:
                t = self._engine.open(text)
            except RuntimeError as e:
                self._failed.emit(token, str(e))
                return
            _log("started; waiting for the file list")
            try:
                if not t.wait_metadata():
                    if token == self._token:
                        self._failed.emit(token, "Couldn’t find anyone sharing that torrent. Check the link, or try again in a minute.")
                    t.stop()
                    return
            except Exception as e:
                _log(f"metadata: {e!r}")
                self._failed.emit(token, str(e) or "That torrent can’t be read.")
                return
            if token != self._token:
                return
            vids = t.videos()
            _log(f"{len(vids)} video file(s) in it")
            self._files = vids
            self._found.emit(token)
            last = 0.0
            while token == self._token and not t._stop.is_set():
                if time.time() - last >= 1.0:
                    last = time.time()
                    sel = t.current
                    ok = bool(sel and sel.buffered())
                    self._tick.emit(token, dict(t.status(), buffered=ok, sel=sel.index if sel else -1, start=sel.start_progress() if sel else 0.0))
                    if sel and not ok and self._phase == "buffering":
                        _log(f"getting the start and end of {sel.name.rsplit('/', 1)[-1]}: {sel.missing()}")
                time.sleep(0.2)
        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def openFile(self, url: str):
        self.open(url.replace("file://", ""))

    @Slot()
    def stop(self):
        self._token += 1
        self._engine.close()
        self._phase, self._info, self._error, self._files = "idle", {}, "", []
        self.changed.emit()

    @Slot(int)
    def choose(self, index: int):
        """Play this file of the torrent (its number from `files`)."""
        t = self._engine.current
        if not t:
            return
        sel = self._wanted = t.select(index)
        self._phase = "buffering"
        self._opened = False
        _log(f"playing {sel.name} ({sel.size / 1e6:.0f} MB)")
        self.changed.emit()
        if sel.buffered():                              # fetched ahead while the last one played: open at once
            self._opened = True
            self._phase = "playing"
            self.changed.emit()
            self._open_player(sel)

    @Slot(int, result=bool)
    def step(self, delta: int) -> bool:
        """Play the next (1) or previous (-1) video in the torrent. False when there is none."""
        t = self._engine.current
        if not t or not t.current:
            return False
        n = t.neighbor(t.current.index, delta)
        if n is None:
            return False
        self.choose(n)
        return True

    @Slot()
    def replay(self):
        t = self._engine.current
        if t and t.current:
            self._open_player(t.current)

    @Slot()
    def backToList(self):
        """Leave the file that is playing; the torrent stays open so another can be chosen."""
        t = self._engine.current
        if t and t.current:
            t.current.stop()
            t.current = None
        self._phase = "choose"
        self.changed.emit()

    # ---- results (UI thread) ------------------------------------------------------------------
    def _on_failed(self, token: int, message: str):
        if token != self._token:
            return
        _log(message)
        self._error, self._phase = message, "idle"
        self.changed.emit()

    def _on_found(self, token: int):
        if token != self._token:
            return
        self._phase = "choose"
        self.changed.emit()

    def _on_tick(self, token: int, st: dict):
        if token != self._token:
            return
        t = self._engine.current
        self._info = {"peers": st.get("peers", 0), "down": st.get("down", 0.0), "progress": st.get("progress", 0.0),
                      "start": st.get("start", 0.0), "state": st.get("state", "")}
        if st.get("buffered") and self._phase == "buffering" and t and t.current and t.current.index == st.get("sel") \
                and not self._opened:
            self._opened = True
            self._phase = "playing"
            self.changed.emit()
            self._open_player(t.current)
            return
        self.changed.emit()

    def _open_player(self, t) -> None:
        tid = f"tt:{abs(hash(t.path)) % 10**10}"
        url = self._yt._proxy.add_file(t.path, t.size, None, t)
        self._c.yt_info[tid] = {"id": tid, "title": t.name.rsplit("/", 1)[-1].rsplit(".", 1)[0], "sub": "Torrent", "levels": [], "res": 0,
                                "quality": "auto", "upgradeTo": 0, "media": "video", "url": url, "exists": True, "pos": 0.0, "dur": 0,
                                "subDelay": 0.0, "cover": "", "icon": "video-x-generic", "yt": False, "isLive": False, "dvr": False,
                                "desc": "", "chapters": [], "captions": [], "views": 0, "uploaded": ""}
        self.ready.emit(tid)
        torrent = self._engine.current
        if torrent:
            nxt = torrent.neighbor(t.index, 1)
            if nxt is not None:
                torrent.prefetch(nxt)
