"""The library: a grid of covers with search, Back/Forward, and the Library / Continue / Favorites tabs."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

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

        self._actions = Gio.SimpleActionGroup()
        for name in ("play", "forget", "find", "cover", "fav", "edit", "remove"):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", getattr(self, f"_do_{name}"))
            self._actions.add_action(act)
        self.insert_action_group("tile", self._actions)
        self._menu_item = None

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
        overlay.set_halign(Gtk.Align.CENTER)                  # the cover keeps its size; the grid cell around it stretches
        box.append(overlay)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.START)
        box.set_size_request(TILE, -1)
        title = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=18)
        title.add_css_class("heading")
        sub = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=22)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        box.append(title)
        box.append(sub)
        box.pic, box.bar, box.title, box.sub = pic, bar, title, sub
        click = Gtk.GestureClick(button=3)                    # right click
        click.connect("pressed", lambda g, n, x, y: self._menu(box, x, y))
        box.add_controller(click)
        hold = Gtk.GestureLongPress()                         # press and hold, for touch
        hold.connect("pressed", lambda g, x, y: self._menu(box, x, y))
        box.add_controller(hold)
        li.set_child(box)

    def _bind(self, factory, li) -> None:
        box, it = li.get_child(), li.get_item().item
        box.item = it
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

    # ---- right-click menu -------------------------------------------------------------------------------
    def _menu(self, box, x, y) -> None:
        it = getattr(box, "item", None)
        if it is None:
            return
        self._menu_item = it
        node = bool(it.node)
        m = Gio.Menu()
        m.append("Open" if node else "Play", "tile.play")
        if self.nav.tab == "continue" and not node:
            m.append("Remove from Continue", "tile.forget")
        sec = Gio.Menu()
        if it.kind == "show" and (node or it.show_key):
            sec.append("Find Episode Names and Artwork", "tile.find")
        elif not node and it.kind in ("movie", "music", "podcast"):
            sec.append("Find Cover Art", "tile.find")
        if not node:
            sec.append("Choose Cover Image…", "tile.cover")
            sec.append("Remove from Favorites" if it.fav else "Add to Favorites", "tile.fav")
            sec.append("Edit Info…", "tile.edit")
        m.append_section(None, sec)
        if not node:
            danger = Gio.Menu()
            danger.append("Remove from Library", "tile.remove")
            m.append_section(None, danger)
        pop = Gtk.PopoverMenu.new_from_model(m)
        pop.set_parent(box)
        pop.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def _do_play(self, *_) -> None:
        it = self._menu_item
        if it is None:
            return
        if it.node:
            if self.nav.open_node(it.id):
                self.refresh()
        else:
            visible = [t.item.id for t in self.store if not t.item.node]
            self.win.play(it, self.lib.queue_for(it, visible))

    def _do_forget(self, *_) -> None:
        if self._menu_item and self.lib.clear_resume([self._menu_item.id]):
            self.refresh()

    def _do_find(self, *_) -> None:
        it = self._menu_item
        if it is None:
            return
        if it.kind == "show" and it.show_key:
            items, is_show = self.lib.episodes_of(it.show_key), True
        else:
            items, is_show = [it], False
        self.win.toast("Looking up episode names and artwork…" if is_show else "Searching for cover art…")
        self.win.work(lambda: self.win.enrich(items, force_shows=is_show))

    def _do_cover(self, *_) -> None:
        it = self._menu_item
        if it is None:
            return
        dlg = Gtk.FileDialog(title="Choose a cover image")
        flt = Gtk.FileFilter()
        flt.set_name("Images")
        flt.add_mime_type("image/*")
        filters = Gio.ListStore(item_type=Gtk.FileFilter)
        filters.append(flt)
        dlg.set_filters(filters)

        def done(d, result):
            try:
                f = d.open_finish(result)
            except GLib.Error:
                return
            if f and f.get_path():
                self.lib.set_cover_file(it, f.get_path())
                self.refresh()
        dlg.open(self.win, None, done)

    def _do_fav(self, *_) -> None:
        it = self._menu_item
        if it:
            it.fav = not it.fav
            self.lib.save()
            self.refresh()

    def _do_edit(self, *_) -> None:
        it = self._menu_item
        if it is None:
            return
        title = Gtk.Entry(text=it.title, activates_default=True)
        sub = Gtk.Entry(text=it.sub, placeholder_text="Subtitle, such as the year", activates_default=True)
        kinds = Gtk.DropDown.new_from_strings([k.name for k in KINDS])
        kinds.set_selected(next((n for n, k in enumerate(KINDS) if k.id == it.kind), 0))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for label, w in (("Title", title), ("Subtitle", sub), ("Type", kinds)):
            box.append(Gtk.Label(label=label, xalign=0, css_classes=["dim-label"]))
            box.append(w)
        dlg = Adw.MessageDialog(transient_for=self.win, heading="Edit Info", extra_child=box)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", "Save")
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")

        def done(d, response):
            if response == "save":
                self.lib.edit(it, title.get_text().strip() or it.title, sub.get_text().strip(), KINDS[kinds.get_selected()].id)
                self.refresh()
        dlg.connect("response", done)
        dlg.present()

    def _do_remove(self, *_) -> None:
        it = self._menu_item
        if it is None:
            return
        dlg = Adw.MessageDialog(transient_for=self.win, heading="Remove from Library?",
                                body=f"“{it.title}” is taken out of Marquee. The file stays where it is.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("remove", "Remove")
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(d, response):
            if response == "remove":
                self.lib.remove(it)
                self.refresh()
        dlg.connect("response", done)
        dlg.present()
