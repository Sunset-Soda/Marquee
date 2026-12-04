"""Podcasts: search for a show or paste its RSS feed, subscribe, and play episodes. The player itself lives in the window (pod_engine.py),
so an episode carries on while you browse elsewhere. The same as the Qt page (qml/PodcastsPage.qml), minus the speed choice: GTK's
media player has no way to change the speed."""
from __future__ import annotations

from types import SimpleNamespace

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from . import thumbs
from .thumbpic import ThumbPic
from .ytmusic_page import label

_css_done = False
TILE = 150


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .pc-art { background: alpha(currentColor, 0.1); border-radius: 6px; }
        .pc-badge { background: @accent_bg_color; border-radius: 9999px; padding: 0 7px; margin: 6px; }
        .pc-badge label { color: @accent_fg_color; font-weight: bold; font-size: 0.85em; }
        .pc-bar { background: alpha(currentColor, 0.07); padding: 8px 12px; }
        button.pc-tile { padding: 4px; border-radius: 8px; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def art(url: str, size: int) -> ThumbPic:
    pic = ThumbPic(size, size)
    pic.add_css_class("pc-art")
    thumbs.fill(pic, url)
    return pic


def fmt(sec: float) -> str:
    s = max(0, int(sec))
    h, m, r = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{r:02d}" if h else f"{m}:{r:02d}"


def bold(lab: Gtk.Label, on: bool) -> None:
    attrs = Pango.AttrList()
    attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD if on else Pango.Weight.NORMAL))
    lab.set_attributes(attrs)


class PodcastsPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model = win.pods
        self.engine = win.pod
        self._sigs: dict[str, object] = {}
        self.ep_rows: dict[str, SimpleNamespace] = {}
        self._ep_for = None
        self._dragging = False
        self._drag_id = 0
        self.model.listeners.append(self._changed)
        self.engine.listeners.append(self._pod_changed)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.back_btn = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back")
        self.back_btn.connect("clicked", lambda *_: self.model.back())
        header.pack_start(self.back_btn)
        self.search = Gtk.SearchEntry(placeholder_text="Search podcasts, or paste an RSS feed or Apple Podcasts link", hexpand=True)
        self.search.connect("activate", lambda *_: self._search())
        header.set_title_widget(Adw.Clamp(maximum_size=560, child=self.search))
        self.subs_btn = Gtk.Button(label="Subscriptions")
        self.subs_btn.connect("clicked", lambda *_: self.model.show_subs())
        header.pack_end(self.subs_btn)
        self.files_btn = Gtk.Button(label="Files on this computer")
        self.files_btn.connect("clicked", lambda *_: self.win.show_local_podcasts())
        header.pack_end(self.files_btn)
        view.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        status = Gtk.Box(spacing=8, margin_start=14, margin_end=14, margin_top=6, margin_bottom=6)
        self.spin = Gtk.Spinner()
        self.status_lab = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        status.append(self.spin)
        status.append(self.status_lab)
        self.status = status
        body.append(status)

        self.stack = Gtk.Stack(vexpand=True)
        self.subs_flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, valign=Gtk.Align.START, row_spacing=10,
                                     column_spacing=10, min_children_per_line=1, max_children_per_line=10, margin_start=10, margin_end=10, margin_top=6, margin_bottom=10)
        self.stack.add_named(Gtk.ScrolledWindow(child=self.subs_flow, hscrollbar_policy=Gtk.PolicyType.NEVER), "subs")
        empty = Adw.StatusPage(icon_name="audio-x-generic-symbolic", title="No podcasts yet",
                               description="Search for a show above, or paste an RSS feed address or an Apple Podcasts link, then press Subscribe.")
        self.stack.add_named(empty, "empty")
        self.results_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"], margin_start=12, margin_end=12, margin_top=6, margin_bottom=12)
        self.results_list.connect("row-activated", lambda _l, r: self.model.open_feed(r.feed))
        self.stack.add_named(Gtk.ScrolledWindow(child=self.results_list, hscrollbar_policy=Gtk.PolicyType.NEVER), "results")
        self.stack.add_named(self._build_show(), "show")
        body.append(self.stack)
        view.set_content(body)

        self.bar = self._build_player()
        view.add_bottom_bar(self.bar)
        self.set_child(view)
        self._changed()
        self._pod_changed()

    # ---- the show page ---------------------------------------------------------------------------------
    def _build_show(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12, margin_end=12, margin_top=6)
        head = Gtk.Box(spacing=14)
        self.show_art_holder = Gtk.Box()
        head.append(self.show_art_holder)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        self.show_title = Gtk.Label(xalign=0, wrap=True, css_classes=["title-2"])
        self.show_author = Gtk.Label(xalign=0, css_classes=["dim-label"], ellipsize=Pango.EllipsizeMode.END)
        self.show_desc = Gtk.Label(xalign=0, wrap=True, lines=3, ellipsize=Pango.EllipsizeMode.END)
        self.sub_btn = Gtk.Button(halign=Gtk.Align.START, margin_top=4)
        self.sub_btn.connect("clicked", self._sub_clicked)
        for w in (self.show_title, self.show_author, self.show_desc, self.sub_btn):
            col.append(w)
        head.append(col)
        box.append(head)
        self.eps_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"], margin_bottom=12)
        box.append(Gtk.ScrolledWindow(child=self.eps_list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        return box

    def _sub_clicked(self, *_) -> None:
        (self.model.unsubscribe if self.model.show().get("subscribed") else self.model.subscribe)()

    # ---- the player bar --------------------------------------------------------------------------------
    def _build_player(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=["pc-bar"], visible=False)
        self.bar_err = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        bar.append(self.bar_err)
        top = Gtk.Box(spacing=8)
        self.bar_art_holder = Gtk.Box()
        top.append(self.bar_art_holder)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.bar_title = label("", bold=True)
        self.bar_sub = label("", "dim-label", "caption")
        col.append(self.bar_title)
        col.append(self.bar_sub)
        top.append(col)

        def button(icon: str, tip: str, cb, cls: str = "flat") -> Gtk.Button:
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER, css_classes=[cls, "circular"] if cls == "suggested-action" else [cls])
            b.connect("clicked", lambda *_: cb())
            return b
        top.append(button("media-seek-backward-symbolic", "Back 15 seconds", lambda: self.engine.skip(-15)))
        self.bar_play = button("media-playback-start-symbolic", "Play / pause", self.engine.toggle, "suggested-action")
        top.append(self.bar_play)
        top.append(button("media-seek-forward-symbolic", "Forward 30 seconds", lambda: self.engine.skip(30)))
        self.RATES = [0.8, 1.0, 1.25, 1.5, 1.75, 2.0]
        cur = self.engine.speed
        self.speed_box = Gtk.DropDown(model=Gtk.StringList.new(["0.8×", "1×", "1.25×", "1.5×", "1.75×", "2×"]), valign=Gtk.Align.CENTER,
                                      selected=self.RATES.index(cur) if cur in self.RATES else 1, tooltip_text="Playback speed")
        self.speed_box.connect("notify::selected", lambda b, _p: self.engine.set_speed(self.RATES[b.get_selected()]))
        top.append(self.speed_box)
        top.append(button("window-close-symbolic", "Stop and close the player", self.engine.stop))
        bar.append(top)
        row = Gtk.Box(spacing=8)
        self.bar_pos = Gtk.Label(css_classes=["dim-label", "caption"], width_chars=6, xalign=0)
        self.bar_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.001)
        self.bar_scale.set_hexpand(True)
        self.bar_scale.set_draw_value(False)
        self.bar_scale.connect("change-value", self._dragged)
        self.bar_dur = Gtk.Label(css_classes=["dim-label", "caption"], width_chars=6, xalign=1)
        for w in (self.bar_pos, self.bar_scale, self.bar_dur):
            row.append(w)
        bar.append(row)
        self._bar_key = ""
        return bar

    def _dragged(self, scale, _scroll, value) -> bool:
        self._dragging = True
        self._drag_id += 1
        mine = self._drag_id

        def done():
            if mine == self._drag_id:
                self._dragging = False
                self.engine.seek(max(0.0, min(1.0, value)) * self.engine.duration())
            return False
        GLib.timeout_add(250, done)
        return False

    def _pod_changed(self) -> None:
        e = self.engine
        self.bar.set_visible(e.active)
        if not e.active:
            self._bar_key = ""
            self._update_playing_marks()
            return
        if self._bar_key != e.key:
            self._bar_key = e.key
            while self.bar_art_holder.get_first_child():
                self.bar_art_holder.remove(self.bar_art_holder.get_first_child())
            self.bar_art_holder.append(art(e.info.get("cover", ""), 44))
            self.bar_title.set_text(e.info.get("title", ""))
            self.bar_sub.set_text(e.info.get("sub", ""))
        self.bar_err.set_text(e.error)
        self.bar_err.set_visible(bool(e.error))
        self.bar_play.set_icon_name("media-playback-pause-symbolic" if e.playing else "media-playback-start-symbolic")
        d, p = e.duration(), e.position()
        self.bar_pos.set_text(fmt(p))
        self.bar_dur.set_text(fmt(d) if d > 0 else "")
        if not self._dragging:
            self.bar_scale.set_value(p / d if d > 0 else 0.0)
        self._update_playing_marks()

    def _update_playing_marks(self) -> None:
        e = self.engine
        for key, r in self.ep_rows.items():
            cur = e.active and e.key == key
            r.play.set_icon_name("media-playback-pause-symbolic" if cur and e.playing else "media-playback-start-symbolic")
            if cur:
                r.play.add_css_class("suggested-action")
            else:
                r.play.remove_css_class("suggested-action")

    # ---- keeping the page in step with the model -------------------------------------------------------
    def opened(self) -> None:
        self.model.refresh_all()

    def _search(self) -> None:
        text = self.search.get_text()
        if text.strip():
            self.model.search(text)
            self.get_root().set_focus(None)

    def _changed(self) -> None:
        m = self.model
        subs = m.subs()
        self.back_btn.set_visible(m.view != "subs")
        self.subs_btn.set_visible(m.view != "subs")
        n = self.win.lib.count("podcast")
        self.files_btn.set_visible(n > 0 and m.view == "subs")
        self.files_btn.set_label(f"Files on this computer ({n})")
        self.status.set_visible(m.busy or bool(m.error))
        self.spin.set_spinning(m.busy)
        self.spin.set_visible(m.busy)
        self.status_lab.set_text(m.label if m.busy else m.error)
        if m.busy:
            self.status_lab.remove_css_class("error")
        else:
            self.status_lab.add_css_class("error")
        if m.view == "subs":
            self.stack.set_visible_child_name("subs" if subs else "empty")
            self._fill_subs(subs)
        elif m.view == "results":
            self.stack.set_visible_child_name("results")
            self._fill_results(m.results())
        else:
            self.stack.set_visible_child_name("show")
            self._fill_show()

    def _fill_subs(self, subs: list[dict]) -> None:
        sig = tuple((s["url"], s["title"], s["unplayed"], s["image"]) for s in subs)
        if sig == self._sigs.get("subs"):
            return
        self._sigs["subs"] = sig
        while self.subs_flow.get_first_child():
            self.subs_flow.remove(self.subs_flow.get_first_child())
        for s in subs:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            ov = Gtk.Overlay()
            ov.set_child(art(s["image"], TILE))
            if s["unplayed"] > 0:
                badge = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.START, css_classes=["pc-badge"])
                badge.append(Gtk.Label(label=str(s["unplayed"])))
                ov.add_overlay(badge)
            col.append(ov)
            col.append(label(s["title"], bold=True))
            col.append(label(s["author"], "dim-label", "caption"))
            col.set_size_request(TILE, -1)
            b = Gtk.Button(child=col, halign=Gtk.Align.START, valign=Gtk.Align.START, css_classes=["flat", "pc-tile"])
            b.connect("clicked", lambda _b, u=s["url"]: self.model.open_feed(u))
            self.subs_flow.append(b)

    def _fill_results(self, results: list[dict]) -> None:
        sig = tuple((r["feed"], r["subscribed"]) for r in results)
        if sig == self._sigs.get("results"):
            return
        self._sigs["results"] = sig
        while self.results_list.get_first_child():
            self.results_list.remove(self.results_list.get_first_child())
        for r in results:
            row = Gtk.ListBoxRow(activatable=True)
            row.feed = r["feed"]
            line = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
            line.append(art(r["image"], 64))
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True, spacing=2)
            col.append(label(r["title"], bold=True))
            col.append(label(r["author"], "dim-label"))
            if r.get("genre"):
                col.append(label(r["genre"], "dim-label", "caption"))
            line.append(col)
            if r["subscribed"]:
                line.append(Gtk.Label(label="Subscribed", css_classes=["dim-label"]))
            line.append(Gtk.Button(label="Open", valign=Gtk.Align.CENTER, can_target=False))
            row.set_child(line)
            self.results_list.append(row)

    def _fill_show(self) -> None:
        m = self.model
        s = m.show()
        if not s:
            return
        if self._sigs.get("show_art") != s["image"]:
            self._sigs["show_art"] = s["image"]
            while self.show_art_holder.get_first_child():
                self.show_art_holder.remove(self.show_art_holder.get_first_child())
            self.show_art_holder.append(art(s["image"], 112))
        self.show_title.set_text(s["title"])
        self.show_author.set_text(s["author"])
        self.show_desc.set_text(s["desc"])
        self.show_desc.set_visible(bool(s["desc"]))
        self.sub_btn.set_label("Unsubscribe" if s["subscribed"] else "Subscribe")
        self.sub_btn.set_icon_name("list-remove-symbolic" if s["subscribed"] else "list-add-symbolic")
        if s["subscribed"]:
            self.sub_btn.remove_css_class("suggested-action")
        else:
            self.sub_btn.add_css_class("suggested-action")
        eps = m.episodes()
        ident = (s["url"], len(eps), eps[0]["key"] if eps else "")
        if ident != self._ep_for:                               # a different show, or new episodes: build the rows again
            self._ep_for = ident
            self.ep_rows = {}
            while self.eps_list.get_first_child():
                self.eps_list.remove(self.eps_list.get_first_child())
            for e in eps:
                self._episode_row(e)
        for e in eps:                                           # otherwise just bring the rows up to date (keeps the place in the list)
            self._update_episode(e)
        self._update_playing_marks()

    def _episode_row(self, e: dict) -> None:
        row = Gtk.ListBoxRow(activatable=True)
        line = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)
        play = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER, css_classes=["circular"])
        play.connect("clicked", lambda *_, k=e["key"]: self._play(k))
        line.append(play)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title = Gtk.Label(label=e["title"], xalign=0, wrap=True, lines=2, ellipsize=Pango.EllipsizeMode.END, wrap_mode=Pango.WrapMode.WORD_CHAR)
        meta = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], ellipsize=Pango.EllipsizeMode.END)
        prog = Gtk.ProgressBar(visible=False)
        desc = Gtk.Label(label=e["desc"], xalign=0, wrap=True, visible=False, css_classes=["dim-label"], selectable=False)
        for w in (title, meta, prog, desc):
            col.append(w)
        line.append(col)
        played = Gtk.Button(valign=Gtk.Align.CENTER, css_classes=["flat", "circular"])
        played.connect("clicked", lambda *_, k=e["key"]: self.model.mark_played(k, not self.model.store.is_played(k)))
        line.append(played)
        row.set_child(line)
        r = SimpleNamespace(row=row, play=play, title=title, meta=meta, prog=prog, desc=desc, played=played, open=False, has_desc=bool(e["desc"]))
        click = Gtk.GestureClick()
        click.connect("released", lambda *_, r=r: self._toggle_open(r))
        col.add_controller(click)
        self.ep_rows[e["key"]] = r
        self.eps_list.append(row)

    def _toggle_open(self, r: SimpleNamespace) -> None:
        r.open = not r.open
        r.title.set_lines(5 if r.open else 2)
        r.desc.set_visible(r.open and r.has_desc)

    def _update_episode(self, e: dict) -> None:
        r = self.ep_rows.get(e["key"])
        if r is None:
            return
        bold(r.title, not e["played"])
        r.title.set_opacity(0.6 if e["played"] else 1.0)
        r.meta.set_text("  ·  ".join(x for x in (e["date"], e["number"], e["durText"], "Played" if e["played"] else "") if x))
        r.prog.set_visible(e["progress"] > 0)
        r.prog.set_fraction(e["progress"])
        r.played.set_icon_name("edit-undo-symbolic" if e["played"] else "object-select-symbolic")
        r.played.set_tooltip_text("Mark as not played" if e["played"] else "Mark as played")

    def _play(self, key: str) -> None:
        e = self.engine
        if e.active and e.key == key:
            e.toggle()
        else:
            e.play(key)
