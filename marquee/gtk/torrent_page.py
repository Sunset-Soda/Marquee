"""The Torrents page: paste a magnet link or pick a .torrent file of your own; it plays while it downloads."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk


def speed(b: float) -> str:
    return f"{b / 1048576:.1f} MB/s" if b > 1048576 else f"{round(b / 1024)} KB/s"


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
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.list.connect("row-activated", lambda lb, r: self.model.choose(r.index))
        self.scroll = Gtk.ScrolledWindow(child=self.list, min_content_height=200, max_content_height=420, propagate_natural_height=True)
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
            self.bar.set_fraction(float(m.info.get("progress", 0.0)))
            self.detail.set_text(("Getting the start of the video…  " if m.phase == "buffering" else "")
                                 + f"{speed(m.info.get('down', 0.0))}  ·  {m.info.get('peers', 0)} peers")
        self.scroll.set_visible(m.phase != "metadata")
        self.again.set_visible(m.phase == "playing")
        self.other.set_visible(m.phase in ("playing", "buffering"))
        sig = (tuple(f["index"] for f in m.files), m.playing)
        if sig != self._sig:                                     # the list is only rebuilt when it, or what plays, changes
            self._sig = sig
            while (c := self.list.get_first_child()):
                self.list.remove(c)
            for f in m.files:
                r = Adw.ActionRow(title=GLib.markup_escape_text(f["name"]), subtitle=f"{f['size'] / 1048576:.0f} MB", activatable=True)
                r.index = f["index"]
                if m.playing == f["name"]:
                    r.add_prefix(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
                self.list.append(r)
        return False
