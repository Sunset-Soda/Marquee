"""The main window: a sidebar of sections on the left, the section's page on the right."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from ..core.library import KINDS, Library
from .library_page import LibraryPage
from .player_page import PlayerPage

# Sections that are not part of the local library. Each one gets its page in a later round.
ONLINE = (("youtube", "YouTube", "media-playback-start-symbolic"), ("ytmusic", "YouTube Music", "multimedia-player-symbolic"),
          ("twitch", "Twitch", "network-wireless-symbolic"), ("shorts", "Shorts", "view-paged-symbolic"),
          ("torrents", "Torrents", "folder-download-symbolic"))


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app, lib: Library):
        super().__init__(application=app, title="Marquee", default_width=1180, default_height=780)
        self.lib = lib
        self.sections: dict[str, Gtk.Widget] = {}

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()                      # section page at the bottom, the player pushed on top of it
        self.toasts.set_child(self.nav)

        self.split = Adw.NavigationSplitView()
        self.split.set_sidebar(self._build_sidebar())
        self.content = Adw.NavigationPage(title="Marquee")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.content.set_child(self.stack)
        self.split.set_content(self.content)
        root = Adw.NavigationPage(title="Marquee")
        root.set_child(self.split)
        self.nav.add(root)
        self.set_content(self.toasts)

        self.library_page = LibraryPage(self)
        self.stack.add_named(self.library_page, "library")
        for sid, title, icon in ONLINE:
            self.stack.add_named(self._soon(title, icon), sid)

        # Look for artwork that is missing, as the app opens (items already tried are skipped). Quietly: no toast.
        missing = [i for i in lib.items if not i.cover and not i.cover_tried]
        if missing:
            self.work(lambda: self.enrich(missing, quiet=True))

        coll, tab = lib.start_view()
        self.library_page.show_collection(coll, tab)
        self.select_section(coll)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)        # drop files or folders on the window to add them
        drop.connect("drop", lambda t, files, x, y: self.add_paths([f.get_path() for f in files.get_files() if f.get_path()]) or True)
        self.add_controller(drop)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

    # ---- sidebar -------------------------------------------------------------------------
    def _build_sidebar(self) -> Adw.NavigationPage:
        self.rows: dict[str, Gtk.ListBoxRow] = {}
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        lst.add_css_class("navigation-sidebar")
        lst.connect("row-selected", self._row_selected)
        for k in KINDS:
            self._add_row(lst, k.id, k.name, k.gtk_icon)
        for sid, title, icon in ONLINE:
            self._add_row(lst, sid, title, icon)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        scroll = Gtk.ScrolledWindow(child=lst, vexpand=True)
        view.set_content(scroll)
        page = Adw.NavigationPage(title="Marquee", child=view)
        self.sidebar_list = lst
        return page

    def _add_row(self, lst: Gtk.ListBox, sid: str, title: str, icon: str) -> None:
        row = Gtk.ListBoxRow()
        row.section_id = sid
        box = Gtk.Box(spacing=12, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
        box.append(Gtk.Image.new_from_icon_name(icon))
        box.append(Gtk.Label(label=title, xalign=0, hexpand=True))
        row.set_child(box)
        lst.append(row)
        self.rows[sid] = row

    def select_section(self, sid: str) -> None:
        row = self.rows.get(sid)
        if row:
            self.sidebar_list.select_row(row)

    def _row_selected(self, lst, row) -> None:
        if row is None:
            return
        sid = row.section_id
        if sid in {k.id for k in KINDS}:
            self.library_page.show_collection(sid)
            self.stack.set_visible_child_name("library")
        else:
            self.stack.set_visible_child_name(sid)
        if self.split.get_collapsed():
            self.split.set_show_content(True)

    def _soon(self, title: str, icon: str) -> Gtk.Widget:
        page = Adw.StatusPage(title=title, icon_name=icon, description="This page comes in the next round of the GTK version.")
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(page)
        return view

    # ---- actions used by the pages ----------------------------------------------------------
    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text))

    def play(self, item, queue: list[str]) -> None:
        if not item.exists:
            self.toast(f"“{item.title}” can’t be found. Is its drive connected?")
            return
        self.nav.push(PlayerPage(self, item, queue))

    def add_paths(self, paths: list[str]) -> None:
        """Add files or folders to the library without freezing the window while they are read, then look up artwork."""
        self.toast("Adding…")

        def work():
            new, skipped = self.lib.add_paths(paths)
            GLib.idle_add(self.library_page.refresh)
            if not new:
                GLib.idle_add(self.toast, "Nothing new to add. Those files are unsupported or already in the library.")
                return
            shows = len({i.show_key for i in new if i.show_key})
            GLib.idle_add(self.toast, f"Added {len(new)}" + (f" ({skipped} skipped)" if skipped else "")
                          + (". Looking up episode names and artwork…" if shows else ". Looking for cover art…"))
            self.enrich(new)
        threading.Thread(target=work, daemon=True).start()

    def enrich(self, items, force_shows: bool = False, quiet: bool = False) -> None:
        """Look up episode names and artwork for these items (call from a worker thread)."""
        from ..core import artwork
        rep = artwork.enrich(self.lib, items, notify=lambda: GLib.idle_add(self.library_page.refresh), force_shows=force_shows)
        GLib.idle_add(self.library_page.refresh)
        if not quiet:
            GLib.idle_add(self.toast, rep.message())

    def work(self, fn) -> None:
        threading.Thread(target=fn, daemon=True).start()
