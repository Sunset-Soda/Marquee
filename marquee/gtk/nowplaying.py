"""Now Playing: the song's cover big on a backdrop coloured from it, the controls, and the lyrics beside them."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from ..core import palette
from . import thumbs
from .lyricsview import LyricsView
from .miniplayer import REPEAT_ICON
from .ytmusic_page import clock, cover, set_cover

_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .np label, .np button, .np image { color: white; }
        .np .np-dim { color: rgba(255,255,255,0.7); }
        .np button.flat:hover { background: rgba(255,255,255,0.15); }
        .np button.np-on { background: rgba(255,255,255,0.25); }
        .np scale trough { background: rgba(255,255,255,0.25); }
        .np scale highlight { background: white; }
        .np scale slider { background: white; min-width: 12px; min-height: 12px; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def palette_from_file(path: str, title: str) -> dict:
    """Backdrop colours from a cover on disk (the same recipe as the Qt version); a steady colour from the title if it can't be read."""
    try:
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 40, 40, False)
        n, stride, px = pb.get_n_channels(), pb.get_rowstride(), pb.get_pixels()
        pix = [(px[y * stride + x * n], px[y * stride + x * n + 1], px[y * stride + x * n + 2], px[y * stride + x * n + 3] if n == 4 else 255)
               for y in range(pb.get_height()) for x in range(pb.get_width())]
        pal = palette.from_pixels(pix)
        if pal:
            return pal.as_dict()
    except Exception as e:
        print(f"marquee: now playing: couldn’t read the cover colours: {e}")
    return palette.fallback(title).as_dict()


class NowPlayingPage(Adw.NavigationPage):
    def __init__(self, win):
        super().__init__(title="Now Playing")
        _css()
        self.win, self.music = win, win.music
        self._cover_url = ""
        self._pal_for = ""
        self._seeking = False
        self._alive = True
        self._bg = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self._bg, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

        view = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.FLAT)
        view.add_css_class("np")
        view.add_css_class("np-bg")
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label())
        self.lyrics_btn = Gtk.ToggleButton(label="Lyrics", active=self.music.lyrics_on, valign=Gtk.Align.CENTER)
        self.lyrics_btn.connect("toggled", lambda b: self.music.set_lyrics_on(b.get_active()))
        header.pack_end(self.lyrics_btn)
        view.add_top_bar(header)

        body = Gtk.Box(spacing=40, margin_start=32, margin_end=32, margin_top=8, margin_bottom=32, halign=Gtk.Align.FILL)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, hexpand=True, width_request=340)
        self.art = cover(320)
        self.art.set_pixel_size(320)
        left.append(self.art)
        self.title = Gtk.Label(xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER, lines=2, ellipsize=Pango.EllipsizeMode.END, margin_top=14)
        self.title.add_css_class("title-2")
        self.sub = Gtk.Label(xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER, ellipsize=Pango.EllipsizeMode.END, lines=2)
        self.sub.add_css_class("np-dim")
        left.append(self.title)
        left.append(self.sub)
        seek = Gtk.Box(spacing=8, margin_top=8)
        self.pos = Gtk.Label(label="0:00", width_chars=5)
        self.pos.add_css_class("caption")
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.001)
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.connect("change-value", self._dragged)
        self.dur = Gtk.Label(label="0:00", width_chars=5)
        self.dur.add_css_class("caption")
        seek.append(self.pos)
        seek.append(self.scale)
        seek.append(self.dur)
        left.append(seek)

        def button(icon, tip, cb, size=None):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
            b.add_css_class("flat")
            if size:
                b.set_child(Gtk.Image(icon_name=icon, pixel_size=size))
            b.connect("clicked", lambda *_: cb())
            return b
        controls = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        self.shuffle = Gtk.ToggleButton(icon_name="media-playlist-shuffle-symbolic", tooltip_text="Shuffle")
        self.shuffle.add_css_class("flat")
        self.shuffle.connect("toggled", lambda b: b.get_active() != self.music.pq.shuffle and self.music.set_shuffle(b.get_active()))
        controls.append(self.shuffle)
        controls.append(button("media-skip-backward-symbolic", "Previous", self.music.previous, 24))
        self.play = button("media-playback-start-symbolic", "Play", self.music.toggle, 32)
        controls.append(self.play)
        controls.append(button("media-skip-forward-symbolic", "Next", self.music.next, 24))
        self.repeat = Gtk.ToggleButton(icon_name=REPEAT_ICON["off"], tooltip_text="Repeat: off")
        self.repeat.add_css_class("flat")
        self.repeat.connect("clicked", lambda *_: self._cycle())
        controls.append(self.repeat)
        left.append(controls)
        body.append(left)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        self.lyrics = LyricsView(self._seek_to)
        right.append(self.lyrics)
        self.offset_row = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        minus = Gtk.Button(label="−0.5 s", tooltip_text="Show the lyrics later")
        plus = Gtk.Button(label="+0.5 s", tooltip_text="Show the lyrics earlier")
        for b in (minus, plus):
            b.add_css_class("flat")
        minus.connect("clicked", lambda *_: self.music.nudge_lyrics(-0.5))
        plus.connect("clicked", lambda *_: self.music.nudge_lyrics(0.5))
        self.offset = Gtk.Button(label="Sync", tooltip_text="Double-click to reset")
        self.offset.add_css_class("flat")
        self.offset.connect("clicked", lambda *_: None)
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", lambda g, n, *_: n == 2 and self.music.set_offset(0.0))
        self.offset.add_controller(dbl)
        for w in (minus, self.offset, plus):
            self.offset_row.append(w)
        right.append(self.offset_row)
        self.revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT, child=right, reveal_child=self.music.lyrics_on, hexpand=True)
        body.append(self.revealer)
        view.set_content(body)
        self.set_child(view)

        self.music.listeners.append(self.refresh)
        self.music.lyrics_listeners.append(self._lyrics)
        self.connect("hidden", self._gone)
        GLib.timeout_add(150, self._fast)
        self.refresh()
        self._lyrics()

    # ---- coming and going ---------------------------------------------------------------------------
    def _gone(self, *_) -> None:
        self._alive = False
        for lst, fn in ((self.music.listeners, self.refresh), (self.music.lyrics_listeners, self._lyrics)):
            if fn in lst:
                lst.remove(fn)
        Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self._bg)

    def _fast(self) -> bool:
        if self._alive:
            self.lyrics.set_pos(self.music.position() + self.music.lyric_offset)
        return self._alive

    # ---- controls -----------------------------------------------------------------------------------
    def _cycle(self) -> None:
        mode = self.music.cycle_repeat()
        self.repeat.set_icon_name(REPEAT_ICON[mode])
        self.repeat.set_tooltip_text(f"Repeat: {mode}")
        self.repeat.set_active(mode != "off")

    def _dragged(self, _s, _scroll, value: float) -> bool:
        d = self.music.duration()
        if d > 0:
            self.music.seek(min(max(value, 0.0), 1.0) * d)
        return False

    def _seek_to(self, t: float) -> None:
        self.music.seek(max(0.0, t - self.music.lyric_offset))

    # ---- what is shown --------------------------------------------------------------------------------
    def refresh(self) -> None:
        m = self.music
        if not m.active:
            if self._alive:
                self.win.nav.pop()
            return
        i = m.info
        self.title.set_label(i.get("title", ""))
        self.sub.set_label(" · ".join(x for x in (i.get("artist", ""), i.get("album", "")) if x) if not m.loading else "Finding the song…")
        url = i.get("cover", "")
        if url != self._cover_url:
            self._cover_url = url
            set_cover(self.art, url)
            self._recolour(m.current, url, i.get("title", ""))
        self.play.set_child(Gtk.Image(icon_name="media-playback-pause-symbolic" if m.playing else "media-playback-start-symbolic", pixel_size=32))
        d, p = m.duration(), m.position()
        self.pos.set_label(clock(p))
        self.dur.set_label(clock(d) if d else "")
        if d > 0:
            self.scale.set_value(min(p / d, 1.0))
        if self.shuffle.get_active() != m.pq.shuffle:
            self.shuffle.set_active(m.pq.shuffle)

    def _recolour(self, tid: str, url: str, title: str) -> None:
        """The backdrop: the fallback colour at once, then the cover's own colours when it has downloaded."""
        self._paint(palette.fallback(title).as_dict())
        if url:
            thumbs.get(url, lambda path: self.music.current == tid and self._paint(palette_from_file(path, title)))

    def _paint(self, pal: dict) -> None:
        self._bg.load_from_string(f".np-bg {{ background: linear-gradient(to bottom right, {pal['c1']}, {pal['c2']} 55%, {pal['base']}); }}")

    def _lyrics(self) -> None:
        m = self.music
        self.revealer.set_reveal_child(m.lyrics_on)
        if self.lyrics_btn.get_active() != m.lyrics_on:
            self.lyrics_btn.set_active(m.lyrics_on)
        self.lyrics.set_lyrics(m.lyric_rows, m.lyric_synced, m.lyric_status)
        self.offset_row.set_visible(m.lyric_synced)
        o = m.lyric_offset
        self.offset.set_label("Sync" if o == 0 else f"{'+' if o > 0 else ''}{o:.1f} s")
