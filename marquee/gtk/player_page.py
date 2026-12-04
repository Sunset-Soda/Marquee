"""The player: GTK's media stream (GStreamer) drawn full-window, with our own control bar that hides when the mouse is idle."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .livestream import open_stream
from . import gstmedia
from .subs import Subtitles
from .ytextras import YtExtras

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
        self.ytlive = False           # a live YouTube stream: recorded while it plays, so it can be paused, rewound and sent back to live
        self.dvr: dict = {}           # {oldest, live, viewerStart, alive}
        self.hist = False             # playing the earlier part of the broadcast ("From the start"), nothing recorded
        self.hist_offset = self.hist_total = 0.0
        self.starting_over = False
        self.opens = 0
        self.scrubbing = False
        self._scrub_id = 0
        self._paused_at = 0.0
        self._still = 0
        self._last_pos = -1.0
        self._retries = 0
        self._announced = False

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
        self.subs = Subtitles(self)
        overlay.add_overlay(self.subs.label)
        self.extras = YtExtras(self)
        overlay.add_overlay(self.extras.revealer)
        view.set_content(overlay)

        self.controls = self._build_controls()
        view.add_bottom_bar(self.controls)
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
        self.start_btn = Gtk.Button(label="⏮ From the start", visible=False, valign=Gtk.Align.CENTER, css_classes=["flat"],
                                    tooltip_text="Go back to where this broadcast began")
        self.start_btn.connect("clicked", self._from_start)
        self.live_btn = Gtk.Button(label="● Live", visible=False, valign=Gtk.Align.CENTER, tooltip_text="Jump to the live edge of the broadcast")
        self.live_btn.connect("clicked", lambda *_: self.go_live(False))
        self.audio_pop = Gtk.Popover(autohide=True)
        self.audio_pop.connect("show", lambda *_: self._build_audio_menu())
        self.audio_btn = Gtk.MenuButton(icon_name="audio-x-generic-symbolic", popover=self.audio_pop, direction=Gtk.ArrowType.UP, visible=False,
                                        valign=Gtk.Align.CENTER, tooltip_text="Audio track", css_classes=["flat"])
        self.RATES = [0.75, 1.0, 1.25, 1.5, 2.0]
        self.rate = 1.0
        self.speed_box = Gtk.DropDown(model=Gtk.StringList.new(["0.75×", "1×", "1.25×", "1.5×", "2×"]), selected=1, visible=False,
                                      valign=Gtk.Align.CENTER, tooltip_text="Playback speed")
        self.speed_box.connect("notify::selected", self._speed_chosen)
        right.append(self.start_btn)
        right.append(self.live_btn)
        right.append(self.extras.list_btn)                 # the same order as the Qt bar: playlist, add, info, subtitles, quality, fullscreen
        right.append(self.extras.add_btn)
        right.append(self.extras.info_btn)
        right.append(self.subs.button)
        right.append(self.extras.quality)
        right.append(self.audio_btn)
        right.append(self.speed_box)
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
        self.subs.load(item)
        self.extras.load(item)
        live = bool(getattr(item, "live", False))
        self.ytlive = bool(getattr(item, "ytlive", False))
        self.dvr, self.hist, self.starting_over = {}, False, False
        self._still, self._last_pos, self._paused_at, self._announced = 0, -1.0, 0.0, False
        self.seek_row.set_visible(not live and not self.ytlive)           # a channel has no length to drag through
        self.live_label.set_visible(live or (self.ytlive and not getattr(item, "dvr", False)))
        self.start_btn.set_visible(self.ytlive)
        self.live_btn.set_visible(self.ytlive)
        self.set_title(item.title)
        self.title.set_title(item.title)
        uri = getattr(item, "uri", "")
        if getattr(item, "media", None) is not None:
            media = item.media                               # a live channel's picture handed over from the preview
        elif self.ytlive:
            self.opens += 1
            media = self._from_stream(open_stream(f"{uri}?back=0&n={self.opens}"))
        elif getattr(item, "stream", None) is not None:
            media = self._from_stream(item.stream)
        elif uri:
            media = gstmedia.GstMedia.for_uri(uri) if gstmedia.available() else Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(uri))
        else:
            media = gstmedia.GstMedia.for_path(item.path) if gstmedia.available() else Gtk.MediaFile.new_for_file(Gio.File.new_for_path(item.path))
        if self.hooks:
            self.hooks.register_player(getattr(item, "video_id", "") or item.id, self)
        self._adopt(media)

    @staticmethod
    def _from_stream(stream):
        """A pipe as a player: GStreamer's when it is there (it has the track and speed menus), GTK's own otherwise."""
        if gstmedia.available():
            return gstmedia.GstMedia.for_stream(stream)
        return Gtk.MediaFile.new_for_input_stream(stream)

    def _adopt(self, media) -> None:
        """Make `media` the picture on screen (and the one the controls talk to)."""
        old = self.media
        self.media = media
        if old is not None and old is not media:
            old.set_playing(False)
            old.clear()
        media.connect("notify::prepared", self._prepared)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", self._failed)
        media.connect("notify::playing", self._playing_changed)
        media.set_volume(self.volume.get_value())
        media.set_muted(self.mute.get_active())
        self.picture.set_paintable(getattr(media, "paintable", media))
        media.set_playing(True)
        self._refresh_menus()
        self._tell_desktop()
        if media.is_prepared():
            self._prepared(media, None)

    # ---- a live YouTube stream ---------------------------------------------------------------------------
    def _swap(self, url: str) -> None:
        """Another stretch of the same stream (each is read from its start through a fresh pipe: a live stream can't be seeked)."""
        self.opens += 1
        self._still, self._last_pos, self._paused_at = 0, -1.0, 0.0
        self._seeked = False
        self._adopt(self._from_stream(open_stream(f"{url}{'&' if '?' in url else '?'}n={self.opens}")))

    def attach(self, back: float) -> None:
        """Join the recording `back` seconds behind live (0 = the live edge) without asking YouTube for anything new."""
        self._swap(f"{self.item.uri}?back={max(0, round(back))}")

    @property
    def position(self) -> float:
        return self.media.get_timestamp() / 1e6 if self.media is not None else 0.0

    @property
    def dvr_on(self) -> bool:
        return self.ytlive and bool(getattr(self.item, "dvr", False)) and bool(self.dvr.get("alive"))

    @property
    def behind(self) -> float:
        d = self.dvr
        return max(0.0, d["live"] - (d["viewerStart"] + self.position)) if self.dvr_on else 0.0

    @property
    def hist_at(self) -> float:
        return min(self.hist_total, self.hist_offset + self.position)

    def go_live(self, full: bool) -> None:
        if not self.ytlive:
            return
        if self.hist:
            self.hist, self.starting_over, full, self.dvr = False, False, True, {}   # leave the earlier part: a fresh start at the live edge
        if not full and self.dvr_on:
            self.attach(0)
            return
        self._still, self._last_pos, self._paused_at = 0, -1.0, 0.0
        if self.hooks:
            self.hooks.reopen_live(self)

    def nudge(self, seconds: float) -> None:
        if self.hist:
            self.hooks.history_open(self.item.video_id, max(0.0, min(self.hist_total, self.hist_at + seconds)))
        elif self.dvr_on:
            self.attach(max(0.0, self.behind - seconds))

    def _from_start(self, *_) -> None:
        if self.starting_over or not self.hooks:
            return
        self.starting_over = True
        self.start_btn.set_label("Fetching…")
        self.hooks.history_open(self.item.video_id, 0.0)

    def history_ready(self, url: str, offset: float, total: float) -> None:
        self.starting_over = False
        self.start_btn.set_label("⏮ From the start")
        first = not self.hist
        self.hist, self.hist_offset, self.hist_total, self.dvr = True, offset, total, {}
        self._swap(url)
        if first:
            self.win.toast(f"Going back {round(total / 60)} minutes, to where this stream began. Press Live to return.")

    def history_failed(self, message: str) -> None:
        self.starting_over = False
        self.start_btn.set_label("⏮ From the start")
        self.win.toast(message)

    def _live_tick(self, n: int) -> None:
        """Every quarter second while a live YouTube stream plays: the rewind bar, and a check that the picture is still moving."""
        if n % 4 == 0 and self.item.dvr and not self.hist and self.hooks:
            self.dvr = self.hooks.dvr_status(self.item)
        d = self.dvr
        show = self.hist or (self.dvr_on and d["live"] - d["oldest"] > 6)
        self.seek_row.set_visible(bool(show))
        self.live_label.set_visible(not show and not self.dvr_on)
        if show:
            lo, hi = (0.0, max(1.0, self.hist_total)) if self.hist else (float(d["oldest"]), max(d["oldest"] + 1.0, d["live"]))
            at = self.hist_at if self.hist else min(hi, d["viewerStart"] + self.position)
            if not self.scrubbing:
                self.seek.set_range(lo, hi)
                self.seek.set_value(at)
                if self.hist:
                    self.elapsed.set_text(fmt(at))
                    self.remaining.set_text(fmt(self.hist_total))
                else:
                    self.elapsed.set_text(f"-{fmt(self.behind)}" if self.behind > 4 else "Live")
                    self.remaining.set_text(f"{fmt(d['live'] - d['oldest'])} rec.")
        playing = bool(self.media and self.media.get_playing())
        away = self.hist or (self.behind > 4 if self.dvr_on else not playing)
        if away:
            self.live_btn.add_css_class("suggested-action")
        else:
            self.live_btn.remove_css_class("suggested-action")
        if n % 12 == 0 and playing and not self.hist:           # about every 3 seconds: has the picture stopped (its addresses ran out)?
            pos = self.position
            if pos == self._last_pos:
                self._still += 1
            else:
                self._still, self._retries = 0, 0
            self._last_pos = pos
            if self._still >= 3 and self._retries < 3:
                self._retries += 1
                print(f"marquee: youtube: the live stream stopped at {pos:.0f}s; starting it again ({self._retries})", flush=True)
                self.go_live(self._retries > 1)

    def _refresh_menus(self) -> None:
        """The audio-track and speed menus: only with GStreamer's player, never for a live channel, and the track menu only when there is a choice."""
        m = self.media
        can = hasattr(m, "set_rate") and not getattr(self.item, "live", False) and not self.ytlive
        tracks = m.audio_tracks() if can else []
        self.audio_btn.set_visible(len(tracks) > 1 and not getattr(self.item, "video_id", ""))
        self.speed_box.set_visible(can)

    def _speed_chosen(self, box, _p) -> None:
        self.rate = self.RATES[box.get_selected()]
        if hasattr(self.media, "set_rate"):
            self.media.set_rate(self.rate)

    def _build_audio_menu(self) -> None:
        m = self.media
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        now = m.current_audio() if hasattr(m, "current_audio") else 0
        for t in (m.audio_tracks() if hasattr(m, "audio_tracks") else []):
            b = Gtk.Button(css_classes=["flat"])
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Image(icon_name="object-select-symbolic", opacity=1.0 if t["index"] == now else 0.0))
            row.append(Gtk.Label(label=t["label"], xalign=0, hexpand=True))
            b.set_child(row)
            b.connect("clicked", lambda _b, i=t["index"]: (self.audio_pop.popdown(), m.set_audio(i)))
            box.append(b)
        self.audio_pop.set_child(box)

    def _prepared(self, media, _p) -> None:
        if media is self.media:
            self._refresh_menus()
            if abs(self.rate - 1.0) > 0.01 and hasattr(media, "set_rate") and media.is_prepared():
                media.set_rate(self.rate)                 # the speed chosen earlier carries over to the next video
        if self._seeked or not media.is_prepared():
            return
        self._seeked = True
        if getattr(self.item, "live", False) or self.ytlive:
            return
        self.seek.set_range(0, max(1.0, media.get_duration() / 1e6))
        if self.item.resumable:                      # carry on where it was left
            media.seek(int(self.item.pos * 1_000_000))

    def _failed(self, media, _p) -> None:
        err = media.get_error()
        if err is not None:
            self.win.toast(f"Can’t play “{self.item.title}”: {err.message}")

    def _ended(self, media, _p) -> None:
        if media is not self.media:
            return
        if media.get_ended() and self.ytlive:
            if self.hist:
                self.win.toast("That was as far as the earlier part goes. Going back to live.")
            self.go_live(True)
            return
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
        if media is self.media and self.ytlive:
            now = GLib.get_monotonic_time() / 1e6
            if not media.get_playing():
                self._paused_at = now
            elif self._paused_at and now - self._paused_at > 15 and not self.dvr_on and not self.hist:
                self._paused_at = 0.0
                print("marquee: youtube: resumed a live stream after a pause; going back to live", flush=True)
                GLib.idle_add(lambda: (self.go_live(True), False)[1])
            else:
                self._paused_at = 0.0
        if not media.get_playing():
            self._wake()                                # keep the controls up while paused

    def toggle(self) -> None:
        if self.media:
            if self.media.get_ended():
                self.media.seek(0)
            self.media.set_playing(not self.media.get_playing())

    def skip(self, seconds: float) -> None:
        if self.ytlive:
            self.nudge(seconds)
            return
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

    def seek_to_seconds(self, t: float) -> None:
        """A chapter or a time link in a description: jump there."""
        if self.media is not None and self.media.is_prepared() and not self.ytlive:
            self.media.seek(int(max(0.0, t) * 1_000_000))

    def fullscreen(self) -> None:
        self.win.set_fullscreened(not self.win.is_fullscreen())

    # ---- the widgets talking to the stream --------------------------------------------------------------
    def _seek_to(self, scale, scroll, value) -> bool:
        if self.ytlive:                                 # a drag on the rewind bar counts when it has stopped moving for a moment
            self.scrubbing = True
            self._scrub_id += 1
            mine = self._scrub_id

            def done():
                if mine != self._scrub_id:
                    return False
                self.scrubbing = False
                if self.hist:
                    self.hooks.history_open(self.item.video_id, value)
                elif self.dvr_on and abs(value - (self.dvr["viewerStart"] + self.position)) > 3:
                    self.attach(max(0.0, self.dvr["live"] - value))
                return False
            GLib.timeout_add(450, done)
            return False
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
        live = bool(getattr(self.item, "live", False))                # a TV channel: Up and Down change channel, as in the Qt version
        if k in ("space", "k"):
            self.toggle()
        elif k == "Left" and not live:
            self.skip(-10)
        elif k == "Right" and not live:
            self.skip(10)
        elif k in ("Up", "Page_Up") and live:
            self.step(1)
        elif k in ("Down", "Page_Down") and live:
            self.step(-1)
        elif k == "Up":
            self.volume.set_value(min(1.0, self.volume.get_value() + 0.05))
        elif k == "Down":
            self.volume.set_value(max(0.0, self.volume.get_value() - 0.05))
        elif k in ("n", "N"):
            self.step(1)
        elif k in ("p", "P"):
            self.step(-1)
        elif k in ("f", "F"):
            self.fullscreen()
        elif k in ("q", "Q") and self.extras.vid:
            self.extras.toggle("list")
        elif k in ("i", "I") and self.extras.vid:
            self.extras.toggle("info")
        elif k in ("c", "C"):
            self.subs.toggle()
        elif k in ("m", "M"):
            self.mute.set_active(not self.mute.get_active())
        elif k == "Escape":
            if self.extras.kind:
                self.extras.show("")
            else:
                self.win.nav.pop()                                           # back to where it was opened (this also leaves fullscreen)
        else:
            return False
        self._wake()
        return True

    # ---- time and saving ------------------------------------------------------------------------------
    def _tick(self) -> bool:
        if self._closing:
            return False
        m = self.media
        if self.ytlive:
            self._ticks = getattr(self, "_ticks", 0) + 1
            self._live_tick(self._ticks)
            return True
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
        if m is None or not m.is_prepared() or not self._seeked or self.ytlive:
            return
        pos, dur = m.get_timestamp() / 1e6, m.get_duration() / 1e6
        if pos > 0 and not m.get_ended():
            self._record(self.item, pos, dur)
