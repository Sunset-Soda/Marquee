"""The bar at the bottom of the window while music plays: cover, title, controls, position, shuffle, repeat and volume."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from .ytmusic_page import clock, cover, set_cover

REPEAT_ICON = {"off": "media-playlist-repeat-symbolic", "all": "media-playlist-repeat-symbolic", "one": "media-playlist-repeat-song-symbolic"}


class MiniPlayer(Gtk.Revealer):
    def __init__(self, win):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.win = win
        self.music = win.music
        self._cover_url = ""
        self._seeking = False
        bar = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        bar.add_css_class("toolbar")

        self.art = cover(44)
        bar.append(self.art)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, width_request=200)
        self.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.title.add_css_class("heading")
        self.sub = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.sub.add_css_class("dim-label")
        self.sub.add_css_class("caption")
        text.append(self.title)
        text.append(self.sub)
        bar.append(text)
        click = Gtk.GestureClick()                                 # the cover and title open Now Playing
        click.connect("released", lambda *_: self.win.open_now_playing())
        self.art.add_controller(click)
        click2 = Gtk.GestureClick()
        click2.connect("released", lambda *_: self.win.open_now_playing())
        text.add_controller(click2)

        def button(icon: str, tip: str, cb, circular: bool = False) -> Gtk.Button:
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
            b.add_css_class("flat" if not circular else "circular")
            b.connect("clicked", lambda *_: cb())
            return b
        bar.append(button("media-skip-backward-symbolic", "Previous", self.music.previous))
        self.play = button("media-playback-start-symbolic", "Play", self.music.toggle, circular=True)
        bar.append(self.play)
        bar.append(button("media-skip-forward-symbolic", "Next", self.music.next))

        self.pos = Gtk.Label(label="0:00", width_chars=5)
        self.pos.add_css_class("dim-label")
        self.pos.add_css_class("caption")
        bar.append(self.pos)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.001)
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.connect("change-value", self._dragged)
        bar.append(self.scale)
        self.dur = Gtk.Label(label="0:00", width_chars=5)
        self.dur.add_css_class("dim-label")
        self.dur.add_css_class("caption")
        bar.append(self.dur)

        self.shuffle = Gtk.ToggleButton(icon_name="media-playlist-shuffle-symbolic", tooltip_text="Shuffle", valign=Gtk.Align.CENTER)
        self.shuffle.add_css_class("flat")
        self.shuffle.connect("toggled", lambda b: b.get_active() != self.music.pq.shuffle and self.music.set_shuffle(b.get_active()))
        bar.append(self.shuffle)
        self.repeat = Gtk.ToggleButton(icon_name=REPEAT_ICON["off"], tooltip_text="Repeat: off", valign=Gtk.Align.CENTER)
        self.repeat.add_css_class("flat")
        self.repeat.connect("clicked", lambda *_: self._cycle())
        bar.append(self.repeat)
        self.lyr = Gtk.ToggleButton(icon_name="format-justify-left-symbolic", tooltip_text="Lyrics", valign=Gtk.Align.CENTER)
        self.lyr.add_css_class("flat")
        self.lyr.connect("toggled", lambda b: b.get_active() != self.music.lyrics_on and self._lyrics(b.get_active()))
        bar.append(self.lyr)
        self.volume = Gtk.VolumeButton(value=1.0, valign=Gtk.Align.CENTER)
        self.volume.connect("value-changed", lambda _b, v: self.music.set_volume(v))
        bar.append(self.volume)
        self.chev = button("go-up-symbolic", "Now Playing", lambda: self.win.toggle_now_playing())
        bar.append(self.chev)
        bar.append(button("window-close-symbolic", "Stop", self.music.stop))

        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.append(Gtk.Separator())
        frame.append(bar)
        self.set_child(frame)
        self.music.listeners.append(self.refresh)

    def _lyrics(self, on: bool) -> None:
        self.music.set_lyrics_on(on)
        if on:
            self.win.open_now_playing()                    # lyrics are on the Now Playing page

    def _cycle(self) -> None:
        mode = self.music.cycle_repeat()
        self.repeat.set_icon_name(REPEAT_ICON[mode])
        self.repeat.set_tooltip_text(f"Repeat: {mode}")
        self.repeat.set_active(mode != "off")

    def _dragged(self, _scale, _scroll, value: float) -> bool:
        d = self.music.duration()
        if d > 0:
            self.music.seek(min(max(value, 0.0), 1.0) * d)
        return False

    def refresh(self) -> None:
        m = self.music
        self.set_reveal_child(m.active)
        if not m.active:
            return
        i = m.info
        self.title.set_label(i.get("title", ""))
        self.sub.set_label("Finding the song…" if m.loading else (i.get("artist", "") if not m.error else "Couldn’t play this one"))
        url = i.get("cover", "")
        if url != self._cover_url:
            self._cover_url = url
            set_cover(self.art, url)
        self.play.set_icon_name("media-playback-pause-symbolic" if m.playing else "media-playback-start-symbolic")
        self.play.set_tooltip_text("Pause" if m.playing else "Play")
        d, p = m.duration(), m.position()
        self.pos.set_label(clock(p))
        self.dur.set_label(clock(d) if d else "")
        if d > 0:
            self.scale.set_value(min(p / d, 1.0))
        if self.lyr.get_active() != m.lyrics_on:
            self.lyr.set_active(m.lyrics_on)
        showing = self.win.stack.get_visible_child_name() == "nowplaying"
        self.chev.set_icon_name("go-down-symbolic" if showing else "go-up-symbolic")
        if self.shuffle.get_active() != m.pq.shuffle:
            self.shuffle.set_active(m.pq.shuffle)
