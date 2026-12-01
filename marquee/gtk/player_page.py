"""The player: GTK's own video widget (GStreamer) with its standard controls, resume and play-next."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk


class PlayerPage(Adw.NavigationPage):
    def __init__(self, win, item, queue: list[str]):
        super().__init__(title=item.title)
        self.win, self.lib, self.item = win, win.lib, item
        self.queue = queue or [item.id]
        self._seeked = False
        self._closing = False

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        view.add_top_bar(header)
        nxt = Gtk.Button(icon_name="media-skip-forward-symbolic", tooltip_text="Next")
        nxt.connect("clicked", lambda *_: self.step(1))
        prev = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text="Previous")
        prev.connect("clicked", lambda *_: self.step(-1))
        header.pack_end(nxt)
        header.pack_end(prev)
        full = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Fullscreen")
        full.connect("clicked", lambda *_: win.set_fullscreened(not win.is_fullscreen()))
        header.pack_end(full)

        self.video = Gtk.Video(autoplay=True, hexpand=True, vexpand=True)
        view.set_content(self.video)
        self.set_child(view)
        self.connect("hidden", self._left)
        self._timer = GLib.timeout_add_seconds(5, self._tick)
        self.load(item)

    def _left(self, *_) -> None:
        """The page was closed: remember where it was, then stop the sound."""
        self._save()
        self._closing = True
        self.video.set_file(None)

    def load(self, item) -> None:
        self._save()
        self.item, self._seeked = item, False
        self.set_title(item.title)
        self.video.set_file(Gio.File.new_for_path(item.path))
        stream = self.video.get_media_stream()
        if stream is not None:
            stream.connect("notify::prepared", self._prepared)
            stream.connect("notify::ended", self._ended)
            stream.connect("notify::error", self._failed)
            if stream.get_prepared():
                self._prepared(stream, None)

    def _prepared(self, stream, _p) -> None:
        if self._seeked or not stream.get_prepared():
            return
        self._seeked = True
        if self.item.resumable:                      # carry on where it was left
            stream.seek(int(self.item.pos * 1_000_000))

    def _failed(self, stream, _p) -> None:
        err = stream.get_error()
        if err is not None:
            self.win.toast(f"Can’t play “{self.item.title}”: {err.message}")

    def _ended(self, stream, _p) -> None:
        if stream.get_ended():
            self.lib.record_position(self.item, 0.0, stream.get_duration() / 1e6)
            if not self.step(1):
                self.win.nav.pop()

    def step(self, delta: int) -> bool:
        ids = self.queue
        if self.item.id not in ids:
            return False
        at = ids.index(self.item.id) + delta
        if not 0 <= at < len(ids):
            return False
        nxt = self.lib.by_id(ids[at])
        if nxt is None or not nxt.exists:
            return False
        self.load(nxt)
        return True

    def _tick(self) -> bool:
        if self._closing:
            return False
        self._save()
        return True

    def _save(self, *_) -> None:
        stream = self.video.get_media_stream()
        if stream is None or not stream.get_prepared() or not self._seeked:
            return
        pos, dur = stream.get_timestamp() / 1e6, stream.get_duration() / 1e6
        if pos > 0 and not stream.get_ended():
            self.lib.record_position(self.item, pos, dur)
