"""The Torrents page: paste a magnet link or pick a .torrent file of your own; it plays while it downloads."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk


def speed(b: float) -> str:
    return f"{b / 1048576:.1f} MB/s" if b > 1048576 else f"{round(b / 1024)} KB/s"


class FileRow(GObject.Object):
    def __init__(self, f: dict):
        super().__init__()
        self.index, self.name, self.size = f["index"], f["name"], f["size"]


class TorrentPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.model = win.torrents
        self._sig = None
        self._pending = False
        self.model.listeners.append(self._changed)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar(title_widget=Adw.WindowTitle(title="Torrents")))
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18, margin_start=12, margin_end=12)
        clamp = Adw.Clamp(maximum_size=720, child=col, valign=Gtk.Align.START)

        self.warn = Adw.Banner(title=self.model.hint, revealed=not self.model.available)
        col.append(self.warn)
        self.err = Gtk.Label(xalign=0, wrap=True)
        self.err.add_css_class("error")
        col.append(self.err)
        intro = Gtk.Label(xalign=0, wrap=True, label="Open a magnet link or a .torrent file of your own. You pick a video from the list and it plays while it "
                          "downloads; the others aren’t downloaded. What it downloads is deleted when you stop or close it.")
        intro.add_css_class("dim-label")
        col.append(intro)

        row = Gtk.Box(spacing=6)
        self.entry = Gtk.Entry(placeholder_text="magnet:?xt=urn:btih:…", hexpand=True)
        self.entry.connect("activate", lambda *_: self.model.open(self.entry.get_text()))
        self.play_btn = Gtk.Button(label="Play")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.connect("clicked", lambda *_: self.model.open(self.entry.get_text()))
        self.file_btn = Gtk.Button(label="Open .torrent…", icon_name="document-open-symbolic")
        self.file_btn.connect("clicked", lambda *_: self._pick())
        for w in (self.entry, self.play_btn, self.file_btn):
            row.append(w)
        self.row = row
        col.append(row)

        self.status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.headline = Gtk.Label(xalign=0, ellipsize=2, css_classes=["heading"])
        self.bar = Gtk.ProgressBar()
        self.detail = Gtk.Label(xalign=0, css_classes=["dim-label"])
        # a torrent can hold thousands of videos: a list that only builds the rows on screen
        self.store = Gio.ListStore(item_type=FileRow)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.list = Gtk.ListView(model=Gtk.NoSelection(model=self.store), factory=factory, single_click_activate=True)
        self.list.add_css_class("rich-list")
        self.list.connect("activate", lambda lv, pos: self.model.choose(self.store.get_item(pos).index))
        self.scroll = Gtk.ScrolledWindow(child=self.list, min_content_height=320, vexpand=False)
        self.scroll.set_size_request(-1, 360)
        self.scroll.add_css_class("card")
        self._playing = ""
        buttons = Gtk.Box(spacing=6)
        self.again = Gtk.Button(label="Play again")
        self.again.connect("clicked", lambda *_: self.model.replay())
        self.other = Gtk.Button(label="Choose another")
        self.other.connect("clicked", lambda *_: self.model.back_to_list())
        stop = Gtk.Button(label="Stop")
        stop.connect("clicked", lambda *_: self.model.stop())
        for w in (self.again, self.other, stop):
            buttons.append(w)
        for w in (self.headline, self.bar, self.detail, self.scroll, buttons):
            self.status.append(w)
        col.append(self.status)

        view.set_content(Gtk.ScrolledWindow(child=clamp, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.set_child(view)
        self._refresh()
        GLib.timeout_add(300, self._pulse)

    def _pulse(self) -> bool:
        if self.model.phase == "metadata":
            self.bar.pulse()
        return True

    def _pick(self) -> None:
        dlg = Gtk.FileDialog(title="Open a .torrent file")
        flt = Gtk.FileFilter()
        flt.set_name("Torrent files")
        flt.add_pattern("*.torrent")
        flts = Gio.ListStore(item_type=Gtk.FileFilter)
        flts.append(flt)
        dlg.set_filters(flts)

        def chosen(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            if f.get_path():
                self.model.open(f.get_path())
        dlg.open(self.win, None, chosen)

    def _changed(self) -> None:
        if not self._pending:
            self._pending = True
            GLib.idle_add(self._refresh)

    def _refresh(self) -> bool:
        self._pending = False
        m = self.model
        idle = m.phase == "idle"
        self.err.set_text(m.error)
        self.err.set_visible(bool(m.error))
        for w in (self.entry, self.play_btn, self.file_btn):
            w.set_sensitive(m.available and idle)
        self.status.set_visible(not idle)
        if idle:
            return False
        self.headline.set_text({"metadata": "Looking for the torrent…", "choose": "Pick one to play"}.get(m.phase, m.playing))
        self.bar.set_visible(m.phase != "choose")
        if m.phase == "metadata":
            self.detail.set_text("Finding people who share it…")
        else:
            have, need = m.info.get("start", (0, 0))
            if m.phase == "buffering" and need:             # the bar is what the player is waiting for, not the whole file
                self.bar.set_fraction(have / need)
                lead = f"Getting the start of the video: {have / 1048576:.0f} of {need / 1048576:.0f} MB  ·  "
            else:
                self.bar.set_fraction(float(m.info.get("progress", 0.0)))
                lead = ""
            self.detail.set_text(lead + f"{speed(m.info.get('down', 0.0))}  ·  {m.info.get('peers', 0)} peers")
        self.scroll.set_visible(m.phase != "metadata")
        self.again.set_visible(m.phase == "playing")
        self.other.set_visible(m.phase in ("playing", "buffering"))
        files = tuple(f["index"] for f in m.files)
        if files != self._sig:                                   # a new list
            self._sig = files
            self.store.remove_all()
            self.store.splice(0, 0, [FileRow(f) for f in m.files])
            self._playing = ""
        if m.playing != self._playing:                           # only the rows on screen are redone, to move the play mark
            self._playing = m.playing
            n = self.store.get_n_items()
            if n:
                self.store.items_changed(0, n, n)
        return False

    def _setup(self, factory, li) -> None:
        box = Gtk.Box(spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        mark = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=16)
        name = Gtk.Label(xalign=0, hexpand=True, ellipsize=2)
        size = Gtk.Label(css_classes=["dim-label"])
        for w in (mark, name, size):
            box.append(w)
        box.mark, box.name, box.size = mark, name, size
        li.set_child(box)

    def _bind(self, factory, li) -> None:
        box, f = li.get_child(), li.get_item()
        box.name.set_text(f.name)
        box.size.set_text(f"{f.size / 1048576:.0f} MB")
        box.mark.set_opacity(1.0 if f.name == self.model.playing else 0.0)
