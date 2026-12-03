"""The music player: one song at a time out of a play queue, in the window, so it keeps going while you browse.
The bar at the bottom of the window (MiniPlayer) and the media keys both just control and show this."""
from __future__ import annotations

import sys

from gi.repository import Gio, GLib, Gtk

from ..core.playqueue import PlayQueue


def _log(msg: str) -> None:
    print(f"marquee: music: {msg}", file=sys.stderr, flush=True)


class MusicEngine:
    def __init__(self, win):
        self.win = win
        self.pq = PlayQueue()
        self.media: Gtk.MediaFile | None = None
        self.current = ""                    # the track id that is playing, or loading
        self.loading = False
        self.error = ""
        self.volume = 1.0
        self.listeners: list = []
        GLib.timeout_add(500, self._tick)

    # ---- what the bar shows ---------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return bool(self.current)

    @property
    def info(self) -> dict:
        return self.win.ytm.known.get(self.current, {}) if self.current else {}

    @property
    def playing(self) -> bool:
        return bool(self.media and self.media.get_playing())

    def position(self) -> float:
        return self.media.get_timestamp() / 1e6 if self.media and self.media.is_prepared() else 0.0

    def duration(self) -> float:
        d = self.media.get_duration() / 1e6 if self.media and self.media.is_prepared() else 0.0
        return d or float(self.info.get("dur") or 0)

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()
        i = self.info
        self.win.mpris.update(i.get("title", ""), i.get("artist", ""), i.get("cover", ""), self.playing, self.active)

    def _tick(self) -> bool:
        if self.active:
            for fn in list(self.listeners):
                fn()
        return True

    # ---- playing ---------------------------------------------------------------------------------------
    def start(self, tracks: list[dict], index: int) -> None:
        """Make `tracks` the queue and play the one at `index`."""
        rows = [t for t in tracks if isinstance(t, dict) and t.get("id")]
        if not rows or not 0 <= index < len(rows):
            return
        self.win.ytm._remember(rows)
        ids = [t["id"] for t in rows]
        self.pq.start(ids, ids[index])
        self.play(ids[index])

    def _drop_media(self) -> None:
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
            self.media = None

    def play(self, track_id: str) -> None:
        self._drop_media()
        self.current, self.loading, self.error = track_id, True, ""
        self.pq.play(track_id)
        self.changed()
        ytm = self.win.ytm
        ytm.resolve(track_id, lambda info: self._ready(track_id, info), lambda msg: self._failed(track_id, msg))

    def _ready(self, track_id: str, info: dict) -> None:
        if self.current != track_id:                     # you picked something else while this was loading
            return
        ytm = self.win.ytm
        media = self.media = Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(ytm.address(info)))
        media.set_volume(self.volume)
        media.connect("notify::ended", lambda m, _p: m.get_ended() and self.next(True))
        media.connect("notify::error", lambda m, _p: m.get_error() and self._failed(track_id, m.get_error().message))
        media.connect("notify::playing", lambda *_: self.changed())
        media.connect("notify::prepared", lambda *_: self.changed())
        media.set_playing(True)
        self.loading = False
        t = ytm.known.get(track_id)
        if t:
            ytm.store.played(t)
            ytm.changed()
        ytm.prefetch(self.pq.peek())
        self.changed()

    def _failed(self, track_id: str, msg: str) -> None:
        if self.current != track_id:
            return
        _log(f"{track_id}: {msg}")
        self.loading = False
        self.error = f"Couldn’t play “{self.info.get('title') or 'this song'}”. {msg}"
        self.win.toast(self.error[:160])
        self.changed()

    def toggle(self) -> None:
        if self.media:
            self.media.set_playing(not self.media.get_playing())

    def next(self, auto: bool = False) -> None:
        n = self.pq.next(auto)
        if n:
            self.play(n)
        elif auto:
            self.stop()

    def previous(self) -> None:
        if self.position() > 3:
            self.seek(0.0)
            return
        n = self.pq.previous()
        if n:
            self.play(n)
        else:
            self.seek(0.0)

    def seek(self, seconds: float) -> None:
        if self.media and self.media.is_prepared() and self.media.is_seekable():
            self.media.seek(int(max(0.0, seconds) * 1e6))

    def stop(self) -> None:
        self._drop_media()
        self.current, self.loading, self.error = "", False, ""
        self.changed()

    def pause(self) -> None:
        if self.media:
            self.media.set_playing(False)

    def set_volume(self, v: float) -> None:
        self.volume = v
        if self.media:
            self.media.set_volume(v)

    def set_shuffle(self, on: bool) -> None:
        self.pq.set_shuffle(on)
        self.win.ytm.prefetch(self.pq.peek())
        self.changed()

    def cycle_repeat(self) -> str:
        mode = self.pq.cycle_repeat()
        self.changed()
        return mode

    def command(self, cmd: str) -> None:
        """A media key."""
        if cmd == "playpause":
            self.toggle()
        elif cmd == "play" and self.media:
            self.media.set_playing(True)
        elif cmd == "pause":
            self.pause()
        elif cmd == "next":
            self.next()
        elif cmd == "previous":
            self.previous()
        elif cmd == "stop":
            self.stop()
