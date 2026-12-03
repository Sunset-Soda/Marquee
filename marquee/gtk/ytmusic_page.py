"""The YouTube Music page: search, album / artist / playlist pages, recently played. The songs play in the window's music player
(music.py), so the bar at the bottom, the media keys and the queue all work while you browse."""
from __future__ import annotations

import random

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import thumbs
from .ytmusic_model import KINDS

TILE = 160
_css_done = False
KIND_TITLES = {"songs": "Songs", "albums": "Albums", "artists": "Artists", "playlists": "Playlists"}


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .ym-cover { background: alpha(currentColor, 0.08); border-radius: 8px; }
        .ym-round { border-radius: 9999px; }
        row.ym-row { border-radius: 12px; margin: 1px 0; }
        row.ym-playing { background: alpha(@accent_bg_color, 0.2); }
        row.ym-playing .ym-title { color: @accent_color; font-weight: bold; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def clock(sec: float) -> str:
    s = int(round(sec))
    return f"{s // 60}:{s % 60:02d}"


def span(sec: float) -> str:
    m = round(sec / 60)
    if m < 1:
        return ""
    return f"{m // 60} hr {m % 60} min" if m >= 60 else f"{m} min"


def cover(size: int, url: str = "", round_: bool = False) -> Gtk.Image:
    """A square picture at a fixed size that fills in once it has downloaded."""
    img = Gtk.Image(pixel_size=size, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN)
    img.set_size_request(size, size)
    img.add_css_class("ym-cover")
    if round_:
        img.add_css_class("ym-round")
    set_cover(img, url)
    return img


def set_cover(img: Gtk.Image, url: str) -> None:
    def show(path: str) -> None:
        try:
            with open(path, "rb") as f:
                img.set_from_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(f.read())))
        except (GLib.Error, OSError):
            pass
    if url:
        thumbs.get(url, show)


def label(text: str, *classes: str, lines: int = 1, bold: bool = False, chars: int = -1) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=0, ellipsize=Pango.EllipsizeMode.END, lines=lines, wrap=lines > 1,
                    wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=1 if lines == 1 else chars)
    for c in classes:
        lab.add_css_class(c)
    if bold:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        lab.set_attributes(attrs)
    return lab


class YtMusicPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model = win.ytm
        self.music = win.music
        self._sig = None
        self.rows: dict[str, list[Gtk.ListBoxRow]] = {}       # track id -> its rows on screen, to mark the one that plays
        self._marked = ""
        self.list_mode = bool(win.lib.prefs.get("ytm_list_mode", False))      # albums, artists and playlists as rows instead of tiles
        self.model.listeners.append(self._changed)
        self.music.listeners.append(self._music_changed)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back")
        self.back.connect("clicked", lambda *_: self.model.back() if self.model.stack else self.model.home())
        header.pack_start(self.back)
        self.search = Gtk.SearchEntry(placeholder_text="Search songs, albums and artists", hexpand=True, max_width_chars=40)
        self.search.connect("activate", self._search)
        clamp = Adw.Clamp(maximum_size=480, child=self.search)
        header.set_title_widget(clamp)
        self.spinner = Gtk.Spinner()
        header.pack_end(self.spinner)
        self.list_btn = Gtk.ToggleButton(icon_name="view-list-symbolic", tooltip_text="List view", active=self.list_mode)
        self.list_btn.connect("toggled", self._list_toggled)
        header.pack_end(self.list_btn)
        menu = Gio.Menu()
        menu.append("Clear Recently Played", "ym.clear")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="More"))
        view.add_top_bar(header)
        grp = Gio.SimpleActionGroup()
        a = Gio.SimpleAction.new("clear", None)
        a.connect("activate", lambda *_: self.model.clear_recent())
        grp.add_action(a)
        self.insert_action_group("ym", grp)

        self.banner = Adw.Banner(title="Playing songs needs yt-dlp. Fedora: sudo dnf install yt-dlp nodejs ffmpeg-free", revealed=False)
        view.add_top_bar(self.banner)
        self.error = Adw.Banner(button_label="Try Again", revealed=False)
        self.error.connect("button-clicked", lambda *_: self.model.retry())
        view.add_top_bar(self.error)

        self.holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scroll = Gtk.ScrolledWindow(child=self.holder, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        view.set_content(self.scroll)
        self.set_child(view)
        self.connect("map", lambda *_: self._changed())

    def opened(self) -> None:
        self._changed()

    # ---- state -----------------------------------------------------------------------------------------
    def _list_toggled(self, btn) -> None:
        self.list_mode = btn.get_active()
        self.win.lib.prefs["ytm_list_mode"] = self.list_mode
        self.win.lib.save()
        self._sig = None
        self._changed()

    def _search(self, *_) -> None:
        self.model.search(self.search.get_text())

    def _fingerprint(self):
        m = self.model
        v = m.view
        return (m.query, m.kind, tuple(sorted(m.loaded)), id(v) if v else 0, v.get("loading"), v.get("error"), len(m.stack),
                tuple(t["id"] for t in m.recent[:3]), len(m.recent), tuple(len(m.res[k]) for k in KINDS), m.busy_search, self.list_mode)

    def _changed(self) -> None:
        if not self.get_mapped():
            return
        m = self.model
        self.spinner.set_spinning(bool(m.busy))
        self.back.set_visible(bool(m.stack) or m.searched)
        self.banner.set_revealed(not self.win.yt.available)
        err = m.error and not (m.view and m.view.get("error"))
        self.error.set_title(m.error if err else "")
        self.error.set_revealed(bool(err))
        sig = self._fingerprint()
        if sig == self._sig:
            return
        self._sig = sig
        self._render()

    def _music_changed(self) -> None:
        cur = self.music.current
        if cur != self._marked:
            self._mark()

    def _mark(self) -> None:
        for rows in self.rows.values():
            for r in rows:
                r.remove_css_class("ym-playing")
        self._marked = self.music.current
        for r in self.rows.get(self._marked, []):
            r.add_css_class("ym-playing")

    # ---- drawing ---------------------------------------------------------------------------------------
    def _clear(self) -> None:
        self.rows = {}
        child = self.holder.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.holder.remove(child)
            child = nxt

    def _column(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=24, margin_start=16, margin_end=16)
        clamp = Adw.Clamp(maximum_size=1100, child=box, tightening_threshold=800)
        self.holder.append(clamp)
        return box

    def _render(self) -> None:
        self._clear()
        m = self.model
        if m.stack:
            v = m.view
            if v["type"] == "artist":
                self._artist(v)
            else:
                self._tracklist(v)
        elif m.searched:
            self._results()
        else:
            self._home()
        self._mark()
        self.scroll.get_vadjustment().set_value(0)

    def _empty(self, box: Gtk.Box, title: str, desc: str = "", icon: str = "audio-x-generic-symbolic") -> None:
        box.append(Adw.StatusPage(title=title, description=desc, icon_name=icon, vexpand=True))

    def _home(self) -> None:
        box = self._column()
        recent = self.model.recent
        if not recent:
            from .window import icon_widget
            status = Adw.StatusPage(title="YouTube Music", description="Search for songs, albums and artists. What you play shows up here.", vexpand=True)
            status.set_child(icon_widget("ytmusic", 96))
            box.append(status)
            return
        box.append(label("Recently Played", "title-2", bold=True))
        box.append(self._songs(recent))

    def _songs(self, tracks: list[dict], numbered: bool = False, show_album: bool = False) -> Gtk.ListBox:
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, activate_on_single_click=True)
        for i, t in enumerate(tracks):
            row = Gtk.ListBoxRow(activatable=True)
            row.add_css_class("ym-row")
            line = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=10, margin_end=14)
            if numbered:
                n = Gtk.Label(label=str(t.get("n") or i + 1), width_chars=3)
                n.add_css_class("dim-label")
                line.append(n)
            else:
                line.append(cover(44, t.get("cover", "")))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
            text.append(label(t.get("title", ""), "ym-title"))
            sub = " · ".join(x for x in (t.get("artist", ""), t.get("album", "") if show_album else "") if x)
            text.append(label(sub, "dim-label", "caption"))
            line.append(text)
            if t.get("dur"):
                d = Gtk.Label(label=clock(t["dur"]))
                d.add_css_class("dim-label")
                line.append(d)
            row.set_child(line)
            row.index = i
            lst.append(row)
            self.rows.setdefault(t["id"], []).append(row)
        lst.connect("row-activated", lambda _l, r: self.music.start(tracks, r.index))
        return lst

    def _sub(self, it: dict, kind: str) -> str:
        if kind == "albums":
            return " · ".join(x for x in (it.get("artist", ""), it.get("year", "")) if x)
        if kind == "albums_a":
            return " · ".join(x for x in (it.get("kind", ""), it.get("year", "")) if x)
        if kind == "playlists":
            return " · ".join(x for x in (it.get("author", ""), f"{it['count']} songs" if it.get("count") else "") if x)
        return "Artist" if kind == "artists" else ""

    def _tile_rows(self, items: list[dict], kind: str) -> Gtk.ListBox:
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, activate_on_single_click=True)
        for it in items:
            row = Gtk.ListBoxRow(activatable=True)
            row.add_css_class("ym-row")
            line = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=10, margin_end=14)
            line.append(cover(56, it.get("cover", ""), round_=(kind == "artists")))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
            text.append(label(it.get("title") or it.get("name") or "", "ym-title"))
            text.append(label(self._sub(it, kind), "dim-label", "caption"))
            line.append(text)
            row.set_child(line)
            row.item = it
            lst.append(row)
        lst.connect("row-activated", lambda _l, r: self._open(kind, r.item))
        return lst

    def _tiles(self, items: list[dict], kind: str):
        if self.list_mode:
            return self._tile_rows(items, kind)
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=1, max_children_per_line=8,
                           column_spacing=12, row_spacing=16, valign=Gtk.Align.START, halign=Gtk.Align.START)
        for it in items:
            btn = Gtk.Button(has_frame=False)
            btn.add_css_class("flat")
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, width_request=TILE, halign=Gtk.Align.START)
            col.append(cover(TILE, it.get("cover", ""), round_=(kind == "artists")))
            title = it.get("title") or it.get("name") or ""
            col.append(label(title, lines=2, bold=True, chars=16))      # a long title must not make every tile wide
            if kind == "albums":
                sub = " · ".join(x for x in (it.get("artist", ""), it.get("year", "")) if x)
            elif kind == "albums_a":
                sub = " · ".join(x for x in (it.get("kind", ""), it.get("year", "")) if x)
            elif kind == "playlists":
                sub = " · ".join(x for x in (it.get("author", ""), f"{it['count']} songs" if it.get("count") else "") if x)
            elif kind == "artists":
                sub = "Artist"
            else:
                sub = " · ".join(x for x in (it.get("kind", ""), it.get("year", "")) if x)
            col.append(label(sub, "dim-label", "caption"))
            btn.set_child(col)
            btn.connect("clicked", lambda _b, it=it: self._open(kind, it))
            flow.append(btn)
        return flow

    def _open(self, kind: str, it: dict) -> None:
        m = self.model
        if kind in ("albums", "albums_a"):
            m.open_album(it["id"], it.get("title", ""), it.get("cover", ""))
        elif kind == "artists":
            m.open_artist(it["id"], it.get("name", ""), it.get("cover", ""))
        else:
            m.open_playlist(it["id"], it.get("title", ""), it.get("cover", ""))

    def _results(self) -> None:
        m = self.model
        box = self._column()
        tabs = Gtk.Box(halign=Gtk.Align.CENTER)
        tabs.add_css_class("linked")
        first = None
        for k in KINDS:
            b = Gtk.ToggleButton(label=KIND_TITLES[k], group=first, active=(k == m.kind))
            first = first or b
            b.connect("toggled", lambda btn, k=k: btn.get_active() and k != m.kind and m.show_kind(k))
            tabs.append(b)
        box.append(tabs)
        items = m.res[m.kind]
        if not items:
            if m.kind in m.loaded and not m.busy_search:
                self._empty(box, f"No {m.kind} found", "Try different words.", "system-search-symbolic")
            else:
                box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32, margin_top=48))
            return
        box.append(self._songs(items, show_album=True) if m.kind == "songs" else self._tiles(items, m.kind))

    def _play_buttons(self, tracks: list[dict]) -> Gtk.Box:
        row = Gtk.Box(spacing=8)
        play = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Play", sensitive=bool(tracks))
        play.add_css_class("circular")
        play.add_css_class("suggested-action")
        play.connect("clicked", lambda *_: self.music.start(tracks, 0))
        shuf = Gtk.Button(icon_name="media-playlist-shuffle-symbolic", tooltip_text="Shuffle", sensitive=bool(tracks))
        shuf.add_css_class("circular")

        def shuffle(*_):
            mixed = list(tracks)
            random.shuffle(mixed)
            self.music.start(mixed, 0)
        shuf.connect("clicked", shuffle)
        row.append(play)
        row.append(shuf)
        return row

    def _tracklist(self, v: dict) -> None:
        box = self._column()
        head = Gtk.Box(spacing=16, margin_bottom=6)
        head.append(cover(160, v.get("cover", "")))
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        t = label(v.get("title", ""), "title-1", lines=2, bold=True)
        info.append(t)
        tracks = v.get("tracks") or []
        if v["type"] == "album":
            sub = " · ".join(x for x in (v.get("artist", ""), v.get("kind", ""), v.get("year", "")) if x)
        else:
            sub = v.get("author", "")
        if tracks:
            sub = " · ".join(x for x in (sub, f"{len(tracks)} songs", span(v.get("dur", 0))) if x)
        info.append(label(sub or ("Loading…" if v.get("loading") else ""), "dim-label"))
        info.append(self._play_buttons(tracks))
        if v["type"] == "album" and v.get("artistId"):
            go = Gtk.Button(label=f"Go to {v.get('artist') or 'artist'}", halign=Gtk.Align.START)
            go.add_css_class("flat")
            go.connect("clicked", lambda *_: self.model.open_artist(v["artistId"], v.get("artist", ""), ""))
            info.append(go)
        head.append(info)
        box.append(head)
        if v.get("error"):
            self._empty(box, "Couldn’t load this", v["error"], "dialog-error-symbolic")
        elif v.get("loading"):
            box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32, margin_top=24))
        else:
            box.append(self._songs(tracks, numbered=v["type"] == "album"))

    def _artist(self, v: dict) -> None:
        box = self._column()
        head = Gtk.Box(spacing=16, margin_bottom=6)
        head.append(cover(140, v.get("cover", ""), round_=True))
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        info.append(label(v.get("name") or v.get("title", ""), "title-1", lines=2, bold=True))
        info.append(label("Loading…" if v.get("loading") else (v.get("listeners") or "Artist"), "dim-label"))
        if v.get("songs"):
            info.append(self._play_buttons(v["songs"]))
        head.append(info)
        box.append(head)
        if v.get("error"):
            self._empty(box, "Couldn’t load this artist", v["error"], "dialog-error-symbolic")
            return
        if v.get("loading"):
            box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32, margin_top=24))
            return
        if v.get("songs"):
            box.append(label("Top Songs", "title-3", bold=True))
            box.append(self._songs(v["songs"]))
        if v.get("albums"):
            box.append(label("Albums", "title-3", bold=True))
            box.append(self._tiles(v["albums"], "albums_a"))
        if v.get("singles"):
            box.append(label("Singles and EPs", "title-3", bold=True))
            box.append(self._tiles(v["singles"], "albums_a"))
