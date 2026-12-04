"""The YouTube page: your subscriptions' newest videos, recommended, history, your own playlists, search, channel pages."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..core import youtube as yt
from . import thumbs
from .youtube_model import YoutubeModel

CARD_W, CARD_H = 240, 135
TABS = (("subs", "Subscriptions"), ("recs", "Recommended"), ("history", "History"), ("lists", "My Playlists"))
_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .yt-badge { background: alpha(black, 0.75); color: white; border-radius: 4px; padding: 1px 6px; font-size: 0.8em; font-weight: bold; margin: 6px; }
        .yt-watched { background: alpha(black, 0.7); color: white; border-radius: 4px; padding: 1px 6px; font-size: 0.8em; margin: 6px; }
        .yt-live { background: #e62117; }
        button.yt-plus { background: alpha(black, 0.8); color: white; border-radius: 15px; min-width: 30px; min-height: 30px; padding: 0; margin: 6px; }
        button.yt-plus:hover { background: #e62117; }
        progressbar.yt-progress trough { min-height: 3px; background: transparent; border: none; }
        progressbar.yt-progress progress { min-height: 3px; background: #e62117; border-radius: 0; }
        .yt-thumb { background: alpha(currentColor, 0.08); border-radius: 8px; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def popup_menu(parent: Gtk.Widget, x: float, y: float, entries: list[tuple[str, object]]) -> None:
    """A small right-click menu: entries are (label, callback)."""
    pop = Gtk.Popover(has_arrow=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=4, margin_bottom=4, margin_start=4, margin_end=4)
    for label, cb in entries:
        b = Gtk.Button(label=label, halign=Gtk.Align.FILL)
        b.add_css_class("flat")
        b.get_child().set_halign(Gtk.Align.START)
        b.connect("clicked", lambda _b, cb=cb: (pop.popdown(), cb()))
        box.append(b)
    pop.set_child(box)
    pop.set_parent(parent)
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
    pop.set_pointing_to(rect)
    pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
    pop.popup()


def ask_text(win, heading: str, label: str, start: str, done) -> None:
    dlg = Adw.MessageDialog(transient_for=win, heading=heading)
    entry = Gtk.Entry(text=start, placeholder_text=label, activates_default=True)
    dlg.set_extra_child(entry)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", "OK")
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("ok")
    dlg.connect("response", lambda d, r: done(entry.get_text().strip()) if r == "ok" and entry.get_text().strip() else None)
    dlg.present()


class YoutubePage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model: YoutubeModel = win.yt
        self.tab, self.mode = "subs", "subs"
        self._sig = None
        self._pending = False
        self._started = False
        self.model.listeners.append(self._changed)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back")
        self.back.connect("clicked", lambda *_: self.go_back())
        header.pack_start(self.back)
        self.title = Adw.WindowTitle(title="YouTube")
        header.set_title_widget(self.title)

        menu = Gio.Menu()
        menu.append("Refresh", "yt.refresh")
        menu.append("Import Subscriptions…", "yt.import")
        menu.append("Clear Watch History…", "yt.clear")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="More"))
        self.list_btn = Gtk.ToggleButton(icon_name="view-list-symbolic", tooltip_text="List view", active=self.model.store.list_mode)
        self.list_btn.connect("toggled", self._list_toggled)
        header.pack_end(self.list_btn)
        self.search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text="Search or paste a YouTube link")
        header.pack_end(self.search_btn)
        view.add_top_bar(header)

        grp = Gio.SimpleActionGroup()
        for name, cb in (("refresh", self.reload), ("import", self.import_subs), ("clear", self.clear_history)):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_, cb=cb: cb())
            grp.add_action(a)
        self.insert_action_group("yt", grp)

        self.search = Gtk.SearchEntry(placeholder_text="Search YouTube or paste a link", hexpand=True)
        self.search.connect("activate", self._search_enter)
        self.live_only = Gtk.ToggleButton(label="Live", tooltip_text="Search for streams that are live now")
        self.live_only.connect("toggled", lambda *_: self._search_enter())
        row = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        row.append(self.search)
        row.append(self.live_only)
        bar = Gtk.SearchBar(child=row)
        bar.connect_entry(self.search)
        self.search_btn.bind_property("active", bar, "search-mode-enabled", GObject.BindingFlags.BIDIRECTIONAL)
        view.add_top_bar(bar)

        self.tabs = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=6, margin_bottom=6)
        self.tabs.add_css_class("linked")
        self.tab_btns: dict[str, Gtk.ToggleButton] = {}
        first = None
        for tid, label in TABS:
            b = Gtk.ToggleButton(label=label, group=first)
            first = first or b
            b.connect("toggled", self._tab, tid)
            self.tabs.append(b)
            self.tab_btns[tid] = b
        view.add_top_bar(self.tabs)

        # the content: a scrolling column with an optional strip above the videos
        self.column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=6, margin_bottom=12, margin_start=12, margin_end=12)
        self.strip_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.column.append(self.strip_holder)
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=1, max_children_per_line=8,
                                column_spacing=12, row_spacing=16, valign=Gtk.Align.START, halign=Gtk.Align.FILL)
        self.column.append(self.flow)
        self.empty = Adw.StatusPage(icon_name="video-x-generic-symbolic")
        self.empty_holder = Gtk.Box(halign=Gtk.Align.CENTER)
        self.empty.set_child(self.empty_holder)
        self.stack = Gtk.Stack()
        self.stack.add_named(Gtk.ScrolledWindow(child=self.column, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER), "videos")
        self.stack.add_named(self.empty, "empty")
        view.set_content(self.stack)

        status = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=4, margin_bottom=4)
        self.spinner = Gtk.Spinner()
        self.status = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
        self.status.add_css_class("caption")
        status.append(self.spinner)
        status.append(self.status)
        self.status_box = status
        view.add_bottom_bar(status)
        self.set_child(view)
        self.connect("map", self._mapped)

    # ---- coming and going ------------------------------------------------------------------------------
    def opened(self) -> None:
        """The sidebar row was chosen."""
        if not self._started and self.model.available:
            self._started = True
            if self.model.subs:
                self.model.refresh_feed()
            self.model.refresh_recommended()
        self._changed()

    def _mapped(self, *_) -> None:
        self._changed()

    def reload(self) -> None:
        if self.mode == "channel" and self.model.channel:
            self.model.open_channel(self.model.channel["id"], self.model.channel.get("name", ""))
        elif self.mode == "search":
            self._search_enter()
        else:
            self.model.refresh_feed()
            self.model.refresh_recommended()
        self.win.toast("Refreshing…")

    def go_back(self) -> None:
        if self.mode == "list":
            self.model.close_list()
        elif self.mode == "channel":
            self.model.close_channel()
        self.mode = self.tab
        self.tab_btns[self.tab].set_active(True)
        self._sig = None
        self._changed()

    def _list_toggled(self, btn) -> None:
        self.model.store.set_list_mode(btn.get_active())
        self._sig = None
        self._changed()

    def _tab(self, btn, tid) -> None:
        if not btn.get_active():
            return
        self.tab = tid
        if self.mode in ("search", "channel", "list") or self.mode != tid:
            if self.mode == "list":
                self.model.close_list()
            if self.mode == "channel":
                self.model.close_channel()
        self.mode = tid
        self._changed()

    def _search_enter(self, *_) -> None:
        text = self.search.get_text().strip()
        if self.live_only.get_active() and self.model.available and yt.parse_url(text)[0] not in ("video", "channel"):
            self.mode = "search"
            self.model.search_live(text)
            self._sig = None
            self._changed()
            return
        if not text:
            return
        kind, _ident = yt.parse_url(text)
        if kind == "channel":
            self.mode = "channel"
            self.model.channel = {"id": "", "name": "", "videos": []}
        elif kind != "video":
            self.mode = "search"
        if not self.model.available:
            self._changed()
            return
        if not self.model.open_url(text):
            self.model.search(text)
        self._sig = None
        self._changed()

    # ---- what is shown --------------------------------------------------------------------------------------
    def _videos(self) -> list[dict]:
        m = self.model
        return {"subs": m.feed, "recs": m.recs, "history": m.history, "search": m.results,
                "channel": m.channel.get("videos", []), "list": m.playlist.get("videos", [])}.get(self.mode, [])

    def _changed(self) -> None:
        if not self._pending:
            self._pending = True
            GLib.idle_add(self._refresh)

    def _refresh(self) -> bool:
        self._pending = False
        m = self.model
        self.status.set_text(m.error or m.note)
        self.status.remove_css_class("error")
        if m.error:
            self.status.add_css_class("error")
        busy = bool(m.busy - {"avatars"})
        self.spinner.set_spinning(busy)
        self.spinner.set_visible(busy)
        self.status_box.set_visible(bool(busy or m.error or m.note))
        if not self.get_mapped():
            return False
        top = self.mode in ("subs", "recs", "history", "lists")
        self.tabs.set_visible(top)
        self.back.set_visible(not top)
        self.title.set_title({"search": "Search", "channel": m.channel.get("name") or "Channel",
                              "list": m.playlist.get("title", "Playlist")}.get(self.mode, "YouTube"))
        vids = self._videos()
        sig = (self.mode, tuple(v["id"] for v in vids), tuple(round(m.progress_of(v["id"]), 1) for v in vids), m.store.cover_watched, m.store.list_mode,
               tuple(s["id"] for s in m.subs) if self.mode == "subs" else (),
               tuple((x["id"], x["title"], x["count"]) for x in m.my_lists()) if self.mode == "lists" else (),
               m.channel.get("id", "") if self.mode == "channel" else "",
               m.store.subscribed(m.channel.get("id", "")) if self.mode == "channel" else False,
               m.playlist.get("title", "") if self.mode == "list" else "", m.available,
               bool(m.busy - {"avatars"}) and not vids, m.store.browser)
        if sig == self._sig:
            return False
        self._sig = sig
        self._rebuild(vids)
        return False

    def _show_empty(self, title: str, text: str = "", button: tuple | None = None) -> None:
        self.empty.set_title(title)
        self.empty.set_description(text)
        while (c := self.empty_holder.get_first_child()):
            self.empty_holder.remove(c)
        if button:
            b = Gtk.Button(label=button[0])
            b.add_css_class("pill")
            b.add_css_class("suggested-action")
            b.connect("clicked", lambda *_: button[1]())
            self.empty_holder.append(b)
        self.stack.set_visible_child_name("empty")

    def _rebuild(self, vids: list[dict]) -> None:
        m = self.model
        while (c := self.flow.get_first_child()):
            self.flow.remove(c)
        while (c := self.strip_holder.get_first_child()):
            self.strip_holder.remove(c)
        if not m.available:
            self._show_empty("yt-dlp isn’t installed", "YouTube needs yt-dlp. Install it with your package manager (for example: sudo dnf install yt-dlp, or sudo pacman -S yt-dlp).")
            return
        busy = bool(m.busy - {"avatars"})
        mode = self.mode
        if mode == "lists":
            self._lists_view()
            return
        if mode == "channel":
            self.strip_holder.append(self._channel_header())
        elif mode == "list":
            self.strip_holder.append(self._list_header())
        if not vids:
            if mode == "subs" and not m.subs:
                self._show_empty("No subscriptions yet", "Import the subscriptions.csv from a Google Takeout export, or search for a channel and subscribe.",
                                 ("Import Subscriptions…", self.import_subs))
            elif mode == "recs" and not m.store.browser:
                self._show_empty("Recommended needs a signed-in browser", "Pick the browser you’re signed in to YouTube with in Preferences → YouTube.")
            elif busy:
                self._show_empty("Loading…")
            elif mode == "history":
                self._show_empty("Nothing watched yet", "Videos you play show up here.")
            elif mode == "search":
                self._show_empty("No results", "Try other words.")
            elif mode in ("channel", "list"):
                self.stack.set_visible_child_name("videos")
            else:
                self._show_empty("Nothing here yet", "Press refresh in the menu.")
            return
        self.stack.set_visible_child_name("videos")
        self.flow.set_max_children_per_line(1 if m.store.list_mode else 8)
        self.flow.set_homogeneous(not m.store.list_mode)
        for v in vids:
            self.flow.append(self._card(v))

    # ---- pieces -----------------------------------------------------------------------------------------------
    def _channel_header(self) -> Gtk.Widget:
        m = self.model
        cid, name = m.channel.get("id", ""), m.channel.get("name", "")
        row = Gtk.Box(spacing=12)
        row.append(Gtk.Label(label=name, xalign=0, hexpand=True, ellipsize=3, css_classes=["title-2"]))
        if cid:
            subbed = m.store.subscribed(cid)
            b = Gtk.Button(label="Unsubscribe" if subbed else "Subscribe")
            b.add_css_class("pill")
            if not subbed:
                b.add_css_class("suggested-action")
            b.connect("clicked", lambda *_: (m.unsubscribe(cid) if subbed else m.subscribe(cid, name)))
            row.append(b)
        return row

    def _list_header(self) -> Gtk.Widget:
        m, pl = self.model, self.model.playlist
        row = Gtk.Box(spacing=8)
        row.append(Gtk.Label(label=f"{len(pl.get('videos', []))} videos", xalign=0, hexpand=True, css_classes=["dim-label"]))
        if pl.get("videos"):
            play = Gtk.Button(label="Play All")
            play.add_css_class("suggested-action")
            play.add_css_class("pill")
            play.connect("clicked", lambda *_: self.play(pl["videos"][0]["id"], [v["id"] for v in pl["videos"]]))
            row.append(play)
        ren = Gtk.Button(label="Rename…")
        ren.connect("clicked", lambda *_: ask_text(self.win, "Rename playlist", "Name", pl["title"], lambda t: m.rename_list(pl["id"], t)))
        row.append(ren)
        dele = Gtk.Button(label="Delete")
        dele.add_css_class("destructive-action")
        dele.connect("clicked", lambda *_: self._confirm("Delete this playlist?", f"“{pl['title']}” will be deleted. The videos stay on YouTube.", "Delete",
                                                          lambda: (m.delete_list(pl["id"]), self.go_back())))
        row.append(dele)
        return row

    def _lists_view(self) -> None:
        m = self.model
        head = Gtk.Box(spacing=8)
        head.append(Gtk.Box(hexpand=True))
        new = Gtk.Button(label="New Playlist…", icon_name="list-add-symbolic")
        new.connect("clicked", lambda *_: ask_text(self.win, "New playlist", "Name", "", lambda t: m.create_list(t)))
        head.append(new)
        self.strip_holder.append(head)
        lists = m.my_lists()
        if not lists:
            self.stack.set_visible_child_name("videos")
            lbl = Gtk.Label(label="No playlists yet. Press + on any video to start one.", css_classes=["dim-label"], margin_top=24)
            self.strip_holder.append(lbl)
            return
        self.stack.set_visible_child_name("videos")
        for x in lists:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=CARD_W)
            pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, width_request=CARD_W, height_request=CARD_H)
            pic.add_css_class("yt-thumb")
            thumbs.fill(pic, x["thumb"])
            ov = Gtk.Overlay(child=pic)
            n = Gtk.Label(label=f"{x['count']} videos", halign=Gtk.Align.END, valign=Gtk.Align.END)
            n.add_css_class("yt-badge")
            ov.add_overlay(n)
            box.append(ov)
            box.append(Gtk.Label(label=x["title"], xalign=0, ellipsize=3, css_classes=["heading"]))
            btn = Gtk.Button(child=box)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, lid=x["id"]: self.open_list(lid))
            self.flow.append(btn)

    def _card(self, v: dict) -> Gtk.Widget:
        m = self.model
        d = m.dress(v)
        rows = m.store.list_mode
        cw, ch = (200, 112) if rows else (CARD_W, CARD_H)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if rows else Gtk.Orientation.VERTICAL, spacing=12 if rows else 6,
                      width_request=-1 if rows else CARD_W, halign=Gtk.Align.FILL if rows else Gtk.Align.CENTER, valign=Gtk.Align.START)
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, width_request=cw, height_request=ch)
        pic.add_css_class("yt-thumb")
        thumbs.fill(pic, v.get("thumb", "") or f"https://i.ytimg.com/vi/{v['id']}/mqdefault.jpg")
        play = Gtk.Button(child=pic)                     # the picture is the play button; the badges and the + sit on top of it, not inside it
        play.add_css_class("flat")
        play.add_css_class("card")
        play.connect("clicked", lambda *_: self.play(v["id"], self._queue_for(v)))
        ov = Gtk.Overlay(child=play)
        plus = Gtk.Button(icon_name="list-add-symbolic", halign=Gtk.Align.END, valign=Gtk.Align.END, tooltip_text="Add to a playlist", visible=False)
        plus.add_css_class("yt-plus")
        plus.connect("clicked", lambda b: (setattr(plus, "keep", True), self.add_menu(b, v, lambda: (setattr(plus, "keep", False), plus.set_visible(False)))))
        badge = None
        if d["dur"]:
            badge = Gtk.Label(label=d["dur"], halign=Gtk.Align.END, valign=Gtk.Align.END)
            badge.add_css_class("yt-badge")
            if v.get("live"):
                badge.add_css_class("yt-live")
            badge.set_can_target(False)
        if self.mode != "history" and m.store.cover_watched and v["id"] in m.store.watched_ids():
            w = Gtk.Label(label="✓ Watched", halign=Gtk.Align.START, valign=Gtk.Align.START)
            w.add_css_class("yt-watched")
            w.set_can_target(False)
            ov.add_overlay(w)
        frac = m.progress_of(v["id"])
        if frac > 0:
            bar = Gtk.ProgressBar(valign=Gtk.Align.END, halign=Gtk.Align.FILL, fraction=frac)
            bar.add_css_class("yt-progress")
            bar.set_can_target(False)
            ov.add_overlay(bar)
        if badge:
            ov.add_overlay(badge)
        ov.add_overlay(plus)

        def hover(on: bool) -> None:                      # the + shows while the pointer is over the picture, the length moves left of it
            if not on and getattr(plus, "keep", False):      # the playlist list is open from it: stay until that closes
                return
            plus.set_visible(on)
            if badge:
                badge.set_margin_end(42 if on else 0)
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_: hover(True))
        motion.connect("leave", lambda *_: hover(False))
        ov.add_controller(motion)
        box.append(ov)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER if rows else Gtk.Align.START)
        text.append(Gtk.Label(label=v.get("title", ""), xalign=0, wrap=True, lines=2, ellipsize=3, max_width_chars=26 if not rows else 80, css_classes=["heading"]))
        line = " · ".join(x for x in (v.get("channel", ""), d["meta"]) if x) if rows else ""
        if rows:
            text.append(Gtk.Label(label=line, xalign=0, ellipsize=3, css_classes=["dim-label", "caption"]))
        else:
            if v.get("channel"):
                text.append(Gtk.Label(label=v["channel"], xalign=0, ellipsize=3, max_width_chars=30, css_classes=["dim-label", "caption"]))
            if d["meta"]:
                text.append(Gtk.Label(label=d["meta"], xalign=0, ellipsize=3, max_width_chars=30, css_classes=["dim-label", "caption"], opacity=0.8))
        box.append(text)
        click = Gtk.GestureClick(button=3)
        click.connect("pressed", lambda g, n, x, y: self._menu(box, x, y, v))
        box.add_controller(click)
        hold = Gtk.GestureLongPress()
        hold.connect("pressed", lambda g, x, y: self._menu(box, x, y, v))
        box.add_controller(hold)
        return box

    def _queue_for(self, v: dict) -> list[str]:
        return [x["id"] for x in self.model.playlist.get("videos", [])] if self.mode == "list" else []

    # ---- actions ------------------------------------------------------------------------------------------------
    def play(self, vid: str, queue: list[str] | None = None) -> None:
        self.win.toast("Getting the video…")
        self.model.play(vid, queue=queue or [])

    def open_channel(self, cid: str, name: str) -> None:
        self.mode = "channel"
        self.model.open_channel(cid, name)
        self._sig = None
        self._changed()

    def open_list(self, lid: str) -> None:
        self.mode = "list"
        self.model.open_my_list(lid)
        self._sig = None
        self._changed()

    def _menu(self, widget, x, y, v: dict) -> None:
        m = self.model
        entries = [("Play", lambda: self.play(v["id"], self._queue_for(v))),
                   ("Add to Playlist…", lambda: self.add_menu(widget, v))]
        if v.get("channelId") and self.mode != "channel":
            entries.append(("Go to Channel", lambda: self.open_channel(v["channelId"], v.get("channel", ""))))
        entries.append(("Copy Link", lambda: (widget.get_clipboard().set(f"https://www.youtube.com/watch?v={v['id']}"), self.win.toast("Link copied"))))
        if self.mode == "history":
            entries.append(("Remove from History", lambda: self._drop_history(v["id"])))
        if self.mode == "list":
            entries.append(("Remove from Playlist", lambda: m.remove_from_list(m.playlist["id"], v["id"])))
        popup_menu(widget, x, y, entries)

    def _drop_history(self, vid: str) -> None:
        m = self.model
        m.store.history = [h for h in m.store.history if h["id"] != vid]
        m.store.save()
        m.changed()

    def add_menu(self, anchor: Gtk.Widget, v: dict, closed=None) -> None:
        """Tick the playlists this video is in; or make a new one."""
        m = self.model
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        inside = set(m.lists_with(v["id"]))
        for x in m.my_lists():
            on = x["id"] in inside
            b = Gtk.Button(label=("✓  " if on else "      ") + x["title"], halign=Gtk.Align.FILL)
            b.add_css_class("flat")
            b.get_child().set_halign(Gtk.Align.START)

            def toggle(_b, x=x, on=on):
                pop.popdown()
                if on:
                    m.remove_from_list(x["id"], v["id"])
                else:
                    m.add_to_list(x["id"], v)
                    self.win.toast(f"Added to “{x['title']}”")
            b.connect("clicked", toggle)
            box.append(b)
        entry = Gtk.Entry(placeholder_text="New playlist…", margin_top=4)

        def make(_e):
            name = entry.get_text().strip()
            if name:
                pop.popdown()
                lid = m.create_list(name)
                m.add_to_list(lid, v)
                self.win.toast(f"Added to “{name}”")
        entry.connect("activate", make)
        box.append(entry)
        pop.set_child(box)
        pop.set_parent(anchor)
        pop.connect("closed", lambda p: (closed() if closed else None, GLib.idle_add(p.unparent)))
        pop.popup()

    def import_subs(self) -> None:
        dlg = Gtk.FileDialog(title="Choose subscriptions.csv from your Google Takeout")
        flt = Gtk.FileFilter()
        flt.set_name("CSV files")
        flt.add_pattern("*.csv")
        stores = Gio.ListStore(item_type=Gtk.FileFilter)
        stores.append(flt)
        dlg.set_filters(stores)

        def chosen(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            r = self.model.import_takeout(f.get_path())
            if r is not None:
                added, had = r
                self.win.toast(f"Subscribed to {added} channel{'s' if added != 1 else ''}" + (f" ({had} already)" if had else "")
                               if added or had else "No channels found in that file.")
        dlg.open(self.win, None, chosen)

    def clear_history(self) -> None:
        self._confirm("Clear watch history?", "This also forgets where you were in each video.", "Clear", self.model.clear_history)

    def _confirm(self, heading: str, body: str, verb: str, go) -> None:
        dlg = Adw.MessageDialog(transient_for=self.win, heading=heading, body=body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("go", verb)
        dlg.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda d, r: go() if r == "go" else None)
        dlg.present()
