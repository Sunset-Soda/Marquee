"""The player: GTK's media stream (GStreamer) drawn full-window, with our own control bar that hides when the mouse is idle."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

HIDE_AFTER = 3          # seconds without the mouse moving before the controls go away


_css_loaded = False


def _load_css() -> None:
    global _css_loaded
    if _css_loaded:
        return
    _css_loaded = True
    prov = Gtk.CssProvider()
    prov.load_from_string(".player-stage { background: black; }")
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def fmt(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def icon_button(icon: str, tip: str, cb) -> Gtk.Button:
    b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
    b.add_css_class("flat")
    b.add_css_class("circular")
    b.connect("clicked", lambda *_: cb())
    return b


class PlayerPage(Adw.NavigationPage):
    def __init__(self, win, item, queue: list[str], hooks=None):
        super().__init__(title=item.title)
        self.win, self.lib, self.item = win, win.lib, item
        self.queue = queue or [item.id]
        self.hooks = hooks            # YouTube: where positions are kept, how the queue steps, which page shows which video
        self.media: Gtk.MediaFile | None = None
        self._seeked = False
        self._closing = False
        self._hover_controls = False
        self._hide_id = 0

        view = Adw.ToolbarView(extend_content_to_top_edge=True, extend_content_to_bottom_edge=True)
        view.set_top_bar_style(Adw.ToolbarStyle.RAISED)
        view.set_bottom_bar_style(Adw.ToolbarStyle.RAISED)
        self.view = view

        self.header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=item.title)
        self.header.set_title_widget(self.title)
        view.add_top_bar(self.header)

        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True, vexpand=True)
        _load_css()
        black = Gtk.Box(hexpand=True, vexpand=True)
        black.add_css_class("player-stage")
        overlay = Gtk.Overlay(child=black)
        overlay.add_overlay(self.picture)
        view.set_content(overlay)

        view.add_bottom_bar(self._build_controls())
        self.set_child(view)

        click = Gtk.GestureClick()
        click.connect("released", self._clicked)
        self.picture.add_controller(click)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda *_: self._wake())
        self.add_controller(motion)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self.connect("hidden", self._left)
        self.set_focusable(True)
        self.connect("shown", lambda *_: self.grab_focus())
        self._timer = GLib.timeout_add(250, self._tick)
        self.load(item)
        win.player = self
        self._wake()

    # ---- the control bar ----------------------------------------------------------------------------
    def _build_controls(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)

        seek = Gtk.Box(spacing=10)
        self.elapsed = Gtk.Label(label="0:00", width_chars=5, xalign=1)
        self.elapsed.add_css_class("numeric")
        self.remaining = Gtk.Label(label="-0:00", width_chars=6, xalign=0)
        self.remaining.add_css_class("numeric")
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seek.set_hexpand(True)
        self.seek.set_draw_value(False)
        self.seek.connect("change-value", self._seek_to)
        seek.append(self.elapsed)
        seek.append(self.seek)
        seek.append(self.remaining)
        self.seek_row = seek
        self.live_label = Gtk.Label(label="● LIVE", xalign=0, visible=False, margin_start=4)
        self.live_label.add_css_class("error")
        self.live_label.add_css_class("heading")
        bar.append(seek)
        bar.append(self.live_label)

        row = Gtk.CenterBox()
        left = Gtk.Box(spacing=4)
        self.mute = Gtk.ToggleButton(icon_name="audio-volume-high-symbolic", tooltip_text="Mute (M)", valign=Gtk.Align.CENTER)
        self.mute.add_css_class("flat")
        self.mute.add_css_class("circular")
        self.mute.connect("toggled", self._mute_toggled)
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.05)
        self.volume.set_value(1.0)
        self.volume.set_draw_value(False)
        self.volume.set_size_request(110, -1)
        self.volume.connect("value-changed", self._volume_changed)
        left.append(self.mute)
        left.append(self.volume)
        row.set_start_widget(left)

        mid = Gtk.Box(spacing=6)
        mid.append(icon_button("media-skip-backward-symbolic", "Previous", lambda: self.step(-1)))
        self.play_btn = Gtk.Button(icon_name="media-playback-pause-symbolic", tooltip_text="Play / pause (Space)")
        self.play_btn.add_css_class("circular")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.connect("clicked", lambda *_: self.toggle())
        mid.append(self.play_btn)
        mid.append(icon_button("media-skip-forward-symbolic", "Next", lambda: self.step(1)))
        row.set_center_widget(mid)

        right = Gtk.Box(spacing=4)
        right.append(icon_button("view-fullscreen-symbolic", "Fullscreen (F)", self.fullscreen))
        row.set_end_widget(right)
        bar.append(row)

        hover = Gtk.EventControllerMotion()
        hover.connect("enter", lambda *_: setattr(self, "_hover_controls", True))
        hover.connect("leave", lambda *_: setattr(self, "_hover_controls", False))
        bar.add_controller(hover)
        return bar

    # ---- showing and hiding the controls ------------------------------------------------------------------
    def _wake(self) -> None:
        self.view.set_reveal_top_bars(True)
        self.view.set_reveal_bottom_bars(True)
        self.picture.set_cursor(None)
        if self._hide_id:
            GLib.source_remove(self._hide_id)
        self._hide_id = GLib.timeout_add_seconds(HIDE_AFTER, self._hide)

    def _hide(self) -> bool:
        self._hide_id = 0
        if self._hover_controls or not (self.media and self.media.get_playing()):
            return False
        self.view.set_reveal_top_bars(False)
        self.view.set_reveal_bottom_bars(False)
        self.picture.set_cursor(Gdk.Cursor.new_from_name("none"))
        return False

    # ---- playing -------------------------------------------------------------------------------------
    def load(self, item) -> None:
        self._save()
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
        self.item, self._seeked = item, False
        live = bool(getattr(item, "live", False))
        self.seek_row.set_visible(not live)           # a channel has no length to drag through
        self.live_label.set_visible(live)
        self.set_title(item.title)
        self.title.set_title(item.title)
        uri = getattr(item, "uri", "")
        if getattr(item, "media", None) is not None:
            media = self.media = item.media                  # a live channel's picture handed over from the preview
        elif getattr(item, "stream", None) is not None:
            media = self.media = Gtk.MediaFile.new_for_input_stream(item.stream)
        else:
            media = self.media = Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(uri) if uri else Gio.File.new_for_path(item.path))
        if self.hooks:
            self.hooks.register_player(getattr(item, "video_id", "") or item.id, self)
        media.connect("notify::prepared", self._prepared)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", self._failed)
        media.connect("notify::playing", self._playing_changed)
        media.set_volume(self.volume.get_value())
        media.set_muted(self.mute.get_active())
        self.picture.set_paintable(media)
        media.set_playing(True)
        self._tell_desktop()
        if media.is_prepared():
            self._prepared(media, None)

    def _prepared(self, media, _p) -> None:
        if self._seeked or not media.is_prepared():
            return
        self._seeked = True
        if getattr(self.item, "live", False):
            return
        self.seek.set_range(0, max(1.0, media.get_duration() / 1e6))
        if self.item.resumable:                      # carry on where it was left
            media.seek(int(self.item.pos * 1_000_000))

    def _failed(self, media, _p) -> None:
        err = media.get_error()
        if err is not None:
            self.win.toast(f"Can’t play “{self.item.title}”: {err.message}")

    def _ended(self, media, _p) -> None:
        if media.get_ended() and getattr(self.item, "live", False):
            self.win.toast("The channel stopped sending.")
            return
        if media.get_ended():
            self._record(self.item, 0.0, media.get_duration() / 1e6)
            if not self.step(1):
                self.win.nav.pop()

    def _playing_changed(self, media, _p) -> None:
        self.play_btn.set_icon_name("media-playback-pause-symbolic" if media.get_playing() else "media-playback-start-symbolic")
        self._tell_desktop()
        if not media.get_playing():
            self._wake()                                # keep the controls up while paused

    def toggle(self) -> None:
        if self.media:
            if self.media.get_ended():
                self.media.seek(0)
            self.media.set_playing(not self.media.get_playing())

    def skip(self, seconds: float) -> None:
        m = self.media
        if m and m.is_prepared():
            m.seek(int(max(0.0, min(m.get_duration() / 1e6, m.get_timestamp() / 1e6 + seconds)) * 1_000_000))

    def _tell_desktop(self, active: bool = True) -> None:
        """What the media keys and the desktop's media widget show."""
        art = ""
        try:
            cover = self.lib.cover_for(self.item) if not getattr(self.item, "video_id", "") else ""
            art = Gio.File.new_for_path(cover).get_uri() if cover else ""
        except Exception:
            pass
        self.win.mpris.update(self.item.title, getattr(self.item, "sub", "") or "", art,
                              bool(self.media and self.media.get_playing()), active)

    def _record(self, item, pos: float, dur: float) -> None:
        if self.hooks:
            self.hooks.save_position(item, pos, dur)
        else:
            self.lib.record_position(item, pos, dur)

    def swap_source(self, item) -> None:
        """A bigger picture has arrived: carry on with it from where the playing one is."""
        m = self.media
        item.pos = m.get_timestamp() / 1e6 if m and m.is_prepared() else 0.0
        item.resumable = item.pos > 1
        playing = bool(m and m.get_playing())
        self.load(item)
        if not playing and self.media:
            self.media.set_playing(False)

    def step(self, delta: int) -> bool:
        if self.hooks:
            return self.hooks.step(self, delta)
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

    def fullscreen(self) -> None:
        self.win.set_fullscreened(not self.win.is_fullscreen())

    # ---- the widgets talking to the stream --------------------------------------------------------------
    def _seek_to(self, scale, scroll, value) -> bool:
        if self.media and self.media.is_prepared():
            self.media.seek(int(value * 1_000_000))
        return False                                    # let the slider move to where it was dragged

    def _mute_toggled(self, btn) -> None:
        if self.media:
            self.media.set_muted(btn.get_active())
        btn.set_icon_name("audio-volume-muted-symbolic" if btn.get_active() else "audio-volume-high-symbolic")

    def _volume_changed(self, scale) -> None:
        if self.media:
            self.media.set_volume(scale.get_value())
        if scale.get_value() == 0:
            self.mute.set_icon_name("audio-volume-muted-symbolic")
        elif not self.mute.get_active():
            self.mute.set_icon_name("audio-volume-high-symbolic" if scale.get_value() > 0.5 else "audio-volume-medium-symbolic")

    def _clicked(self, gesture, n_press, x, y) -> None:
        if n_press == 2:
            self.fullscreen()
        elif n_press == 1:
            self.toggle()
        self._wake()

    def _key(self, ctl, keyval, keycode, state) -> bool:
        k = Gdk.keyval_name(keyval)
        if k in ("space", "k"):
            self.toggle()
        elif k == "Left":
            self.skip(-10)
        elif k == "Right":
            self.skip(10)
        elif k == "Up":
            self.volume.set_value(min(1.0, self.volume.get_value() + 0.05))
        elif k == "Down":
            self.volume.set_value(max(0.0, self.volume.get_value() - 0.05))
        elif k in ("f", "F"):
            self.fullscreen()
        elif k in ("m", "M"):
            self.mute.set_active(not self.mute.get_active())
        elif k == "Escape" and self.win.is_fullscreen():
            self.win.set_fullscreened(False)
        else:
            return False
        self._wake()
        return True

    # ---- time and saving ------------------------------------------------------------------------------
    def _tick(self) -> bool:
        if self._closing:
            return False
        m = self.media
        if m and m.is_prepared() and not getattr(self.item, "live", False):
            pos, dur = m.get_timestamp() / 1e6, m.get_duration() / 1e6
            if dur > 0 and abs(self.seek.get_adjustment().get_upper() - dur) > 0.5:
                self.seek.set_range(0, dur)
            self.seek.set_value(pos)
            self.elapsed.set_text(fmt(pos))
            self.remaining.set_text("-" + fmt(dur - pos))
            self._ticks = getattr(self, "_ticks", 0) + 1
            if self._ticks % 20 == 0:                   # about every 5 seconds
                self._save()
        return True

    def _left(self, *_) -> None:
        """The page was closed: remember where it was, then stop the sound."""
        self._save()
        self._closing = True
        if self.win.player is self:
            self.win.player = None
            self.win.mpris.update("", "", "", False, False)
        if self.hooks:
            self.hooks.release_player(self)
        if self._hide_id:
            GLib.source_remove(self._hide_id)
            self._hide_id = 0
        if self.win.is_fullscreen():
            self.win.set_fullscreened(False)
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()

    def _save(self, *_) -> None:
        m = self.media
        if m is None or not m.is_prepared() or not self._seeked:
            return
        pos, dur = m.get_timestamp() / 1e6, m.get_duration() / 1e6
        if pos > 0 and not m.get_ended():
            self._record(self.item, pos, dur)
