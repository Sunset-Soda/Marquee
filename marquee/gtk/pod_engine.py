"""The window's podcast player. Like the music player it lives here, not on a page, so an episode keeps playing while you look at
something else; the Podcasts page shows and controls it. Where you stopped is written every few seconds."""
from __future__ import annotations

import sys

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk


def _log(msg: str) -> None:
    print(f"marquee: podcasts: {msg}", file=sys.stderr, flush=True)


class PodEngine:
    def __init__(self, win):
        self.win = win
        self.media: Gtk.MediaFile | None = None
        self.key = ""
        self.info: dict = {}
        self.error = ""
        self.volume = 1.0
        self.listeners: list = []
        self._resume = 0.0
        self._ticks = 0
        GLib.timeout_add(500, self._tick)

    @property
    def model(self):
        return self.win.pods

    @property
    def active(self) -> bool:
        return bool(self.key)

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

    def _tick(self) -> bool:
        if self.active:
            self._ticks += 1
            if self._ticks % 10 == 0 and self.playing:      # every five seconds
                self.save()
            self.changed()
        return True

    # ---- playing ---------------------------------------------------------------------------------------
    def play(self, key: str) -> None:
        i = self.model.episode_info(key)
        if not i.get("url"):
            return
        if key == self.key and self.media is not None:
            if not self.playing:
                self.media.set_playing(True)
            return
        self.save()
        self._drop()
        self.win.music.stop()                               # one sound at a time
        self.key, self.info, self.error, self._resume = key, i, "", i["pos"]
        try:
            addr = self.win.yt.proxy.add(i["url"], None, buffered=True)
            media = self.media = Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(addr))
        except Exception as e:
            self.error = f"This episode could not be played. {e}"
            self.changed()
            return
        media.set_volume(self.volume)
        media.connect("notify::prepared", self._prepared)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", self._failed)
        media.connect("notify::playing", lambda *_: self.changed())
        media.set_playing(True)
        self.changed()

    def _prepared(self, media, _p) -> None:
        if media is self.media and media.is_prepared() and self._resume > 5:
            at, self._resume = self._resume, 0.0
            if media.is_seekable():
                media.seek(int(at * 1e6))                   # carry on where it was left
        self.changed()

    def _ended(self, media, _p) -> None:
        if media is self.media and media.get_ended() and self.key:
            self.model.mark_played(self.key, True)
            self.changed()

    def _failed(self, media, _p) -> None:
        err = media.get_error()
        if media is self.media and err is not None:
            _log(f"{self.key}: {err.message}")
            self.error = f"This episode could not be played. {err.message}"
            self.changed()

    def _drop(self) -> None:
        m, self.media = self.media, None
        if m is not None:
            m.set_playing(False)
            m.clear()

    def toggle(self) -> None:
        if self.media:
            if self.media.get_ended():
                self.media.seek(0)
            self.media.set_playing(not self.media.get_playing())

    def pause(self) -> None:
        if self.media and self.media.get_playing():
            self.media.set_playing(False)
            self.save()

    def skip(self, seconds: float) -> None:
        d = self.duration()
        self.seek(max(0.0, min(d if d > 0 else 1e9, self.position() + seconds)))

    def seek(self, seconds: float) -> None:
        if self.media and self.media.is_prepared() and self.media.is_seekable():
            self.media.seek(int(max(0.0, seconds) * 1e6))

    def save(self) -> None:
        if self.key and self.media and self.media.is_prepared() and self.duration() > 0:
            self.model.save_position(self.key, self.position(), self.duration())

    def stop(self) -> None:
        self.save()
        self._drop()
        self.key, self.info, self.error = "", {}, ""
        self.changed()

    def set_volume(self, v: float) -> None:
        self.volume = v
        if self.media:
            self.media.set_volume(v)
