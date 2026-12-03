"""The Torrents page's work: open a magnet link or .torrent of your own, list its videos, play the one you pick while it downloads.
The same flow as qt/torrent_ctl.py, using GLib instead of signals. See core/torrents.py."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

from gi.repository import GLib

from ..core import torrents as tt


def _log(msg: str) -> None:
    print(f"marquee: torrents: {msg}", file=sys.stderr, flush=True)


class TorrentModel:
    def __init__(self, win):
        self.win = win
        self.engine = tt.Engine()
        self.listeners: list = []
        self.token = 0
        self.phase = "idle"                 # idle | metadata | choose | buffering | playing
        self.error = ""
        self.info: dict = {}
        self.files: list[dict] = []
        self._opened = False
        self._want = -1                     # the file chosen last, so a tick that still sees the one before doesn't open that
        self._player = None                 # the player page showing a video of this torrent, if one is open

    @property
    def available(self) -> bool:
        return tt.available()

    @property
    def hint(self) -> str:
        return tt.INSTALL_HINT

    @property
    def playing(self) -> str:
        t = self.engine.current
        return t.current.name.rsplit("/", 1)[-1] if t and t.current else ""

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    # ---- opening -------------------------------------------------------------------------------------
    def open(self, text: str) -> None:
        """A magnet link, or the path of a .torrent file."""
        text = (text or "").strip()
        if not text:
            return
        self.token += 1
        token = self.token
        self.error, self.info, self.phase, self.files = "", {}, "metadata", []
        self.changed()

        def work():
            try:
                t = self.engine.open(text)
            except RuntimeError as e:
                GLib.idle_add(self._failed, token, str(e))
                return
            t.head_bytes = 2 * 1024 * 1024                  # GStreamer opens a file on far less than the 8 MB the KDE player wants; reads past it wait for their pieces
            t.always_tail = True                            # GStreamer reads the end of the file at once, so that has to be here first
            _log("started; waiting for the file list")
            try:
                if not t.wait_metadata():
                    if token == self.token:
                        GLib.idle_add(self._failed, token, "Couldn’t find anyone sharing that torrent. Check the link, or try again in a minute.")
                    t.stop()
                    return
            except Exception as e:
                _log(f"metadata: {e!r}")
                GLib.idle_add(self._failed, token, str(e) or "That torrent can’t be read.")
                return
            if token != self.token:
                return
            vids = t.videos()
            _log(f"{len(vids)} video file(s) in it")
            GLib.idle_add(self._found, token, vids)
            last = 0.0
            while token == self.token and not t._stop.is_set():
                if time.time() - last >= 1.0:
                    last = time.time()
                    sel = t.current
                    ok = bool(sel and sel.buffered())
                    GLib.idle_add(self._tick, token, dict(t.status(), buffered=ok, sel=sel.index if sel else -1,
                                                          start=sel.start_progress() if sel else (0, 0)))
                    if sel and not ok and self.phase == "buffering":
                        _log(f"getting the start and end of {sel.name.rsplit('/', 1)[-1]}: {sel.missing()}")
                time.sleep(0.2)
        threading.Thread(target=work, daemon=True).start()

    def stop(self) -> None:
        self.token += 1
        self.engine.close()
        self.phase, self.info, self.error, self.files = "idle", {}, "", []
        self.changed()

    def choose(self, index: int) -> None:
        """Play this file of the torrent (its number from `files`). The asking of pieces is done off the UI thread: with a small
        piece size that is hundreds of calls into libtorrent, and the window would freeze for each."""
        t = self.engine.current
        if not t:
            return
        token = self.token
        self.phase = "buffering"
        self._opened = False
        self._want = index
        self.changed()

        def work():
            sel = t.select(index)
            _log(f"playing {sel.name} ({sel.size / 1e6:.0f} MB)")
            GLib.idle_add(self._chosen, token, sel, sel.buffered())
        threading.Thread(target=work, daemon=True).start()

    def _chosen(self, token: int, sel, ready: bool) -> bool:
        if token != self.token or self._opened:
            return False
        if ready:                                           # fetched ahead while the last one played: open at once
            self._opened = True
            self.phase = "playing"
            self.changed()
            self._open_player(sel)
        return False

    def step(self, page, delta: int) -> bool:
        """The next (1) or previous (-1) video in the torrent (asked by the player). False when there is none."""
        t = self.engine.current
        if not t or not t.current:
            return False
        n = t.neighbor(t.current.index, delta)
        if n is None:
            return False
        self.choose(n)
        return True

    def replay(self) -> None:
        t = self.engine.current
        if t and t.current:
            self._open_player(t.current)

    def back_to_list(self) -> None:
        """Leave the file that is playing; the torrent stays open so another can be chosen."""
        t = self.engine.current
        if t and t.current:
            t.current.stop()
            t.current = None
        self.phase = "choose"
        self.changed()

    # ---- results (UI thread) --------------------------------------------------------------------------
    def _failed(self, token: int, message: str) -> bool:
        if token == self.token:
            _log(message)
            self.error, self.phase = message, "idle"
            self.changed()
        return False

    def _found(self, token: int, vids: list) -> bool:
        if token == self.token:
            self.files, self.phase = vids, "choose"
            self.changed()
        return False

    def _tick(self, token: int, st: dict) -> bool:
        if token != self.token:
            return False
        t = self.engine.current
        self.info = {"peers": st.get("peers", 0), "down": st.get("down", 0.0), "progress": st.get("progress", 0.0), "state": st.get("state", ""), "start": st.get("start", (0, 0))}
        if st.get("buffered") and self.phase == "buffering" and t and t.current and t.current.index == st.get("sel") == self._want and not self._opened:
            self._opened = True
            self.phase = "playing"
            self.changed()
            self._open_player(t.current)
            return False
        self.changed()
        return False

    def _open_player(self, sel) -> None:
        url = self.win.yt.proxy.add_file(sel.path, sel.size, None, sel)
        item = SimpleNamespace(id=f"tt:{abs(hash(sel.path)) % 10**10}", video_id="", title=sel.name.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                               sub="Torrent", path="", uri=url, pos=0.0, resumable=False, exists=True)
        page = self._player
        if page is not None:                                # the next one: carry on in the player that is open
            page.load(item)
        else:
            self.win.play_torrent(item)
        torrent = self.engine.current
        if torrent:
            def ahead():                                    # the next video's start and end, quietly, while this one plays
                nxt = torrent.neighbor(sel.index, 1)
                if nxt is not None:
                    torrent.prefetch(nxt)
            threading.Thread(target=ahead, daemon=True).start()

    # ---- what the player page calls (the same few as the YouTube model) ---------------------------------------
    def register_player(self, key: str, page) -> None:
        self._player = page

    def release_player(self, page) -> None:
        if self._player is page:
            self._player = None

    def save_position(self, item, pos: float, dur: float) -> None:
        pass

    def quit(self) -> None:
        self.engine.close()
