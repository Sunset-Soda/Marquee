"""The library: a grid of covers with search, Back/Forward, and the Library / Continue / Favorites tabs."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ..core.library import KIND, KINDS
from ..core.nav import Navigator, View

TILE = 160


class Tile(GObject.Object):
    def __init__(self, item):
        super().__init__()
        self.item = item


class LibraryPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        self.win, self.lib = win, win.lib
        self.nav = Navigator()

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back")
        self.back.connect("clicked", self._on_back)
        self.fwd = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Forward")
        self.fwd.connect("clicked", lambda *_: self.nav.forward() and self.refresh())
        header.pack_start(self.back)
        header.pack_start(self.fwd)

        self.title = Adw.WindowTitle(title="Library")
        header.set_title_widget(self.title)

        menu = Gio.Menu()
        menu.append("Add files…", "win.add-files")
        menu.append("Add a folder…", "win.add-folder")
        header.pack_end(Gtk.MenuButton(icon_name="list-add-symbolic", tooltip_text="Add to the library", menu_model=menu))
        for name, folder in (("add-files", False), ("add-folder", True)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", self._add, folder)
            win.add_action(act)
        self.search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text="Search")
        header.pack_end(self.search_btn)
        view.add_top_bar(header)

        self.search = Gtk.SearchEntry(placeholder_text="Search", hexpand=True)
        self.search.connect("search-changed", self._query)
        bar = Gtk.SearchBar(child=self.search)
        bar.connect_entry(self.search)
        self.search_btn.bind_property("active", bar, "search-mode-enabled", GObject.BindingFlags.BIDIRECTIONAL)
        view.add_top_bar(bar)

        tabs = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=6, margin_bottom=6)
        tabs.add_css_class("linked")
        self.tab_btns: dict[str, Gtk.ToggleButton] = {}
        first = None
        for tid, label in (("library", "Library"), ("continue", "Continue"), ("favorites", "Favorites")):
            b = Gtk.ToggleButton(label=label, group=first)
            first = first or b
            b.connect("toggled", self._tab, tid)
            tabs.append(b)
            self.tab_btns[tid] = b
        view.add_top_bar(tabs)

        self.store = Gio.ListStore(item_type=Tile)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.grid = Gtk.GridView(model=Gtk.SingleSelection(model=self.store, autoselect=False, can_unselect=True),
                                 factory=factory, single_click_activate=True, max_columns=12, min_columns=2)
        self.grid.connect("activate", self._activate)

        self.empty = Adw.StatusPage(title="Nothing here yet", icon_name="folder-videos-symbolic",
                                    description="Add files or a folder with the + button, or drop them on the window.")
        self.stack = Gtk.Stack()
        self.stack.add_named(Gtk.ScrolledWindow(child=self.grid, vexpand=True), "grid")
        self.stack.add_named(self.empty, "empty")
        view.set_content(self.stack)
        self.set_child(view)

    # ---- what is shown ------------------------------------------------------------------------
    def show_collection(self, cid: str, tab: str = "library") -> None:
        self.nav = Navigator(View(cid, tab))
        self.search.set_text("")
        self.refresh()

    def refresh(self) -> None:
        n = self.nav
        for tid, b in self.tab_btns.items():
            if b.get_active() != (tid == n.tab):
                b.handler_block_by_func(self._tab)
                b.set_active(tid == n.tab)
                b.handler_unblock_by_func(self._tab)
        self.back.set_sensitive(n.can_back or n.drilled)
        self.fwd.set_sensitive(n.can_forward)
        self.title.set_title(self.lib.heading(n.path, n.collection))
        items = self.lib.browse(n.collection, n.tab, n.query, n.path)
        self.store.remove_all()
        for it in items:
            self.store.append(Tile(it))
        self.stack.set_visible_child_name("grid" if items else "empty")
        self.empty.set_description("Nothing matches that." if n.query else
                                   "Add files or a folder with the + button.")
        self.lib.remember_view(n.collection, n.tab)

    def _on_back(self, *_) -> None:
        """Inside a show or an artist, Back goes one level up; at the top it walks the history."""
        if (self.nav.up() if self.nav.drilled else self.nav.back()):
            self.refresh()

    def _tab(self, btn, tid) -> None:
        if btn.get_active() and self.nav.set_tab(tid):
            self.refresh()

    def _query(self, entry) -> None:
        if self.nav.set_query(entry.get_text()):
            self.refresh()

    # ---- the grid ----------------------------------------------------------------------------------
    def _setup(self, factory, li) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        pic.add_css_class("card")
        overlay = Gtk.Overlay(child=pic)
        bar = Gtk.ProgressBar(valign=Gtk.Align.END, halign=Gtk.Align.FILL)
        bar.add_css_class("osd")
        overlay.add_overlay(bar)
        box.append(overlay)
        title = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=18)
        title.add_css_class("heading")
        sub = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=22)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        box.append(title)
        box.append(sub)
        box.pic, box.bar, box.title, box.sub = pic, bar, title, sub
        li.set_child(box)

    def _bind(self, factory, li) -> None:
        box, it = li.get_child(), li.get_item().item
        ratio = KIND[it.kind].ratio if it.kind in KIND else 1.0
        box.pic.set_size_request(TILE, int(TILE / ratio))
        cover = self.lib.cover_for(it)
        if cover:
            box.pic.set_filename(cover)
        else:
            box.pic.set_paintable(None)
        box.title.set_text(it.title)
        box.sub.set_text(it.sub or "")
        box.bar.set_visible(it.progress > 0)
        box.bar.set_fraction(it.progress)

    def _activate(self, grid, position) -> None:
        it = self.store.get_item(position).item
        if it.node:
            if self.nav.open_node(it.id):
                self.refresh()
            return
        visible = [t.item.id for t in self.store if not t.item.node]
        self.win.play(it, self.lib.queue_for(it, visible))

    def _add(self, action, param, folder: bool) -> None:
        dlg = Gtk.FileDialog(title="Add a folder" if folder else "Add files")
        if folder:
            dlg.select_multiple_folders(self.win, None, self._chosen, dlg.select_multiple_folders_finish)
        else:
            dlg.open_multiple(self.win, None, self._chosen, dlg.open_multiple_finish)

    def _chosen(self, dlg, result, finish) -> None:
        try:
            files = finish(result)
        except GLib.Error:
            return                                            # cancelled
        self.win.add_paths([files.get_item(i).get_path() for i in range(files.get_n_items())])
