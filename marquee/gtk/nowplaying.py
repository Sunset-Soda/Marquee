"""Now Playing: the song's cover big on a backdrop coloured from it, the controls, and the lyrics beside them."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from ..core import palette
from . import thumbs
from .lyricsview import LyricsView
from .visualizer import STYLES, Visualizer
from .ytmusic_page import cover, set_cover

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


class NowPlayingPage(Adw.Bin):
    """A page of the window like any other (the sidebar and the bottom bar stay): cover, title and the lyrics. The controls are the bar's."""
    def __init__(self, win):
        super().__init__()
        _css()
        self.win, self.music = win, win.music
        self._cover_url = ""
        self._bg = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self._bg, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self._paint(palette.fallback("").as_dict())

        view = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.FLAT)
        view.add_css_class("np")
        view.add_css_class("np-bg")
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label())
        back = Gtk.Button(icon_name="go-down-symbolic", tooltip_text="Close Now Playing")
        back.connect("clicked", lambda *_: win.close_now_playing())
        header.pack_start(back)
        self.style_pick = Gtk.DropDown.new_from_strings([label for _k, label in STYLES])
        self.style_pick.set_tooltip_text("Visualiser")
        self.viz_style = str(win.lib.prefs.get("viz", "bars"))
        self.style_pick.set_selected(next((i for i, (k, _l) in enumerate(STYLES) if k == self.viz_style), 0))
        self.style_pick.connect("notify::selected", self._style_picked)
        header.pack_end(self.style_pick)
        view.add_top_bar(header)

        body = Gtk.Box(spacing=40, margin_start=32, margin_end=32, margin_top=8, margin_bottom=24)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, hexpand=True, width_request=340)
        self.art = cover(320)
        left.append(self.art)
        self.title = Gtk.Label(xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER, lines=2, ellipsize=Pango.EllipsizeMode.END, margin_top=14)
        self.title.add_css_class("title-1")
        self.sub = Gtk.Label(xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER, ellipsize=Pango.EllipsizeMode.END, lines=2)
        self.sub.add_css_class("np-dim")
        left.append(self.title)
        left.append(self.sub)
        self.small_viz = Visualizer(False)                       # with the lyrics showing, the visualiser sits under the title
        self.small_viz.set_size_request(-1, 120)
        self.small_viz.set_margin_top(12)
        self.small_viz.set_visible(self.music.lyrics_on)
        left.append(self.small_viz)
        body.append(left)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        self.lyrics = LyricsView(self._seek_to)
        right.append(self.lyrics)
        self.offset_row = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        minus = Gtk.Button(label="−0.5 s", tooltip_text="Show the lyrics later")
        plus = Gtk.Button(label="+0.5 s", tooltip_text="Show the lyrics earlier")
        self.offset = Gtk.Button(label="Sync", tooltip_text="Double-click to reset")
        for b in (minus, self.offset, plus):
            b.add_css_class("flat")
            self.offset_row.append(b)
        minus.connect("clicked", lambda *_: self.music.nudge_lyrics(-0.5))
        plus.connect("clicked", lambda *_: self.music.nudge_lyrics(0.5))
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", lambda g, n, *_: n == 2 and self.music.set_offset(0.0))
        self.offset.add_controller(dbl)
        right.append(self.offset_row)
        self.revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT, child=right, reveal_child=self.music.lyrics_on, hexpand=self.music.lyrics_on)
        body.append(self.revealer)
        self.full_viz = Visualizer(True)                         # without them it runs the width of the window behind the cover
        self.full_viz.set_valign(Gtk.Align.START)
        self.full_viz.set_hexpand(True)
        stage = Gtk.Overlay(child=self.full_viz)
        stage.add_overlay(body)
        self.stage = stage
        self._paint(self._pal)
        view.set_content(stage)
        self.set_child(view)

        self.music.listeners.append(self.refresh)
        self.music.lyrics_listeners.append(self._lyrics)
        GLib.timeout_add(33, self._fast)
        self.refresh()
        self._lyrics()

    def _style_picked(self, *_) -> None:
        self.viz_style = STYLES[self.style_pick.get_selected()][0]
        self.win.lib.prefs["viz"] = self.viz_style
        self.win.lib.save()

    def _fast(self) -> bool:
        if not self.get_mapped():
            return True
        m = self.music
        self.lyrics.set_pos(m.position() + m.lyric_offset)
        bands = m.bands() if self.viz_style != "off" else []
        showing = m.lyrics_on
        self.small_viz.set_visible(showing and self.viz_style != "off")
        self.full_viz.set_visible(not showing and self.viz_style != "off")
        wave = m.wave() if self.viz_style == "scope" else None
        (self.small_viz if showing else self.full_viz).update(bands, self.viz_style, wave)
        if not showing:                                          # stand the wide one on the bottom edge of the cover
            ok, b = self.art.compute_bounds(self.stage)
            if ok:
                h = max(1, int(self.art.get_height() * 1.3))
                self.full_viz.set_size_request(-1, h)
                self.full_viz.set_margin_top(max(0, int(b.get_y() + b.get_height() - h * 0.72)))
        return True

    def _seek_to(self, t: float) -> None:
        self.music.seek(max(0.0, t - self.music.lyric_offset))

    def refresh(self) -> None:
        m = self.music
        if not m.active:
            if self.get_mapped():
                self.win.close_now_playing()
            return
        i = m.info
        self.title.set_label(i.get("title", ""))
        self.sub.set_label(i.get("artist", "") if not m.loading else "Finding the song…")
        url = i.get("cover", "")
        if url != self._cover_url:
            self._cover_url = url
            set_cover(self.art, url)
            self._recolour(m.current, url, i.get("title", ""))

    def _recolour(self, tid: str, url: str, title: str) -> None:
        """The backdrop: the fallback colour at once, then the cover's own colours when it has downloaded."""
        self._paint(palette.fallback(title).as_dict())
        if url:
            thumbs.get(url, lambda path: self.music.current == tid and self._paint(palette_from_file(path, title)))

    def _paint(self, pal: dict) -> None:
        self._bg.load_from_string(f".np-bg {{ background: linear-gradient(to bottom right, {pal['c1']}, {pal['c2']} 55%, {pal['base']}); }}")
        for v in (getattr(self, "full_viz", None), getattr(self, "small_viz", None)):
            if v:
                v.set_color(pal["bar"])
        self._pal = pal

    def _lyrics(self) -> None:
        m = self.music
        self.revealer.set_reveal_child(m.lyrics_on)
        self.revealer.set_hexpand(m.lyrics_on)               # a closed one must not take half the page: the cover is centred without lyrics
        self.lyrics.set_lyrics(m.lyric_rows, m.lyric_synced, m.lyric_status)
        self.offset_row.set_visible(m.lyric_synced)
        o = m.lyric_offset
        self.offset.set_label("Sync" if o == 0 else f"{'+' if o > 0 else ''}{o:.1f} s")
