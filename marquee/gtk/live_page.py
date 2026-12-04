"""Live TV: the channel you are on (what is on, what is next, a small live picture) above the TV guide.
Click a channel or programme to preview it; click the picture or double-click a channel to watch full size."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..core import iptv
from . import thumbs

CARD_W = 230
PPM = 5.0                                   # guide pixels per minute
SPAN_BEFORE, SPAN_AFTER = 3600.0, 36 * 3600.0
ROW_H = 48
_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string(".live-sel { background: alpha(currentColor, 0.12); border-radius: 8px; }")
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def show_logo(image: Gtk.Image, path: str) -> None:
    """A channel logo at a fixed size. (A Gtk.Picture would grow to the picture's own size, which for a logo can be huge.)"""
    try:
        with open(path, "rb") as f:
            image.set_from_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(f.read())))
    except (GLib.Error, OSError):
        image.clear()


def clock(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


class ChannelItem(GObject.Object):
    def __init__(self, row: dict):
        super().__init__()
        self.row = row


class LivePage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model = win.live
        self.sel = ""                                   # the channel id highlighted
        self.sel_prog = None                            # a programme picked in the guide; None = what is on now
        self.group = iptv.ALL
        self.query = ""
        self._groups: list[tuple[str, str, int]] = []
        self._sig = None
        self._pending = False
        self._started = False
        self.media = None
        self.cid = ""
        self.gstart = 0.0
        self.pos: dict[str, int] = {}                   # channel id -> its place in the list
        self.model.listeners.append(self._changed)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title="Live TV"))
        menu = Gio.Menu()
        menu.append("Playlists…", "live.playlists")
        menu.append("Refresh Channels and Guide", "live.refresh")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="More"))
        view.add_top_bar(header)
        grp = Gio.SimpleActionGroup()
        for name, cb in (("playlists", self.playlists), ("refresh", lambda: self.model.refresh(True))):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_, cb=cb: cb())
            grp.add_action(a)
        self.insert_action_group("live", grp)

        self.empty = Adw.StatusPage(icon_name="video-display-symbolic", title="No channels yet",
                                    description="Add an M3U playlist (and, if you have one, an XMLTV guide) to get started.")
        b = Gtk.Button(label="Add a Playlist…", halign=Gtk.Align.CENTER)
        b.add_css_class("pill")
        b.add_css_class("suggested-action")
        b.connect("clicked", lambda *_: self.playlists())
        self.empty.set_child(b)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12, margin_end=12, margin_top=8, margin_bottom=4)
        main.append(self._build_stage())
        main.append(self._build_filters())
        main.append(self._build_guide())
        self.stack = Gtk.Stack()
        self.stack.add_named(self.empty, "empty")
        self.stack.add_named(main, "main")
        view.set_content(self.stack)

        status = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=4, margin_bottom=4)
        self.spinner = Gtk.Spinner()
        self.status = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
        self.status.add_css_class("caption")
        status.append(self.spinner)
        status.append(self.status)
        view.add_bottom_bar(status)
        self.set_child(view)
        self.connect("map", lambda *_: self._changed())

    # ---- the pieces ------------------------------------------------------------------------------------------
    def _build_stage(self) -> Gtk.Widget:
        stage = Gtk.Box(spacing=16, valign=Gtk.Align.START)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
        head = Gtk.Box(spacing=10)
        self.s_num = Gtk.Label(css_classes=["title-3", "dim-label"])
        self.s_logo = Gtk.Image(pixel_size=40)
        self.s_name = Gtk.Label(xalign=0, ellipsize=3, hexpand=True, css_classes=["title-2"])
        self.s_fav = Gtk.ToggleButton(icon_name="starred-symbolic", tooltip_text="Favourite", valign=Gtk.Align.CENTER)
        self.s_fav.add_css_class("flat")
        self.s_fav.connect("clicked", lambda b: self._toggle_fav(self.sel) if self.sel else None)
        for w in (self.s_num, self.s_logo, self.s_name, self.s_fav):
            head.append(w)
        self.s_now = Gtk.Label(xalign=0, wrap=True, css_classes=["heading"])
        self.s_bar = Gtk.ProgressBar()
        self.s_desc = Gtk.Label(xalign=0, wrap=True, lines=3, ellipsize=3, css_classes=["dim-label"])
        self.s_next = Gtk.Label(xalign=0, ellipsize=3, css_classes=["caption", "dim-label"])
        btns = Gtk.Box(spacing=8, margin_top=4)
        self.s_watch = Gtk.Button(label="Watch", icon_name="media-playback-start-symbolic")
        self.s_watch.add_css_class("suggested-action")
        self.s_watch.connect("clicked", lambda *_: self.sel and self.model.watch(self.sel))
        self.s_prev = Gtk.Button(label="Preview")
        self.s_prev.connect("clicked", lambda *_: self.sel and self.start_preview(self.sel))
        btns.append(self.s_watch)
        btns.append(self.s_prev)
        for w in (head, self.s_now, self.s_bar, self.s_desc, self.s_next, btns):
            info.append(w)
        stage.append(info)

        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, width_request=256, height_request=144)
        self.picture.add_css_class("card")
        ov = Gtk.Overlay(child=self.picture, valign=Gtk.Align.CENTER)
        self.cover = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=48, opacity=0.6)
        ov.add_overlay(self.cover)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self.sel and self.model.watch(self.sel))
        ov.add_controller(click)
        ov.set_tooltip_text("Watch full size")
        stage.append(ov)
        return stage

    def _build_filters(self) -> Gtk.Widget:
        row = Gtk.Box(spacing=8)
        self.drop = Gtk.DropDown.new_from_strings(["All channels"])
        self.drop.connect("notify::selected", self._group_chosen)
        self.search = Gtk.SearchEntry(placeholder_text="Search channels", hexpand=True)
        self.search.connect("search-changed", self._search_changed)
        now = Gtk.Button(label="Now")
        now.connect("clicked", lambda *_: self.scroll_to_now())
        tonight = Gtk.Button(label="Tonight 8 PM", css_classes=["flat"])
        tonight.connect("clicked", lambda *_: self.scroll_to_tonight())
        morning = Gtk.Button(label="Tomorrow morning", css_classes=["flat"])
        morning.connect("clicked", lambda *_: self.scroll_to_tomorrow_morning())
        for w in (self.drop, self.search, now, tonight, morning):
            row.append(w)
        return row

    def _build_guide(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        total = (SPAN_BEFORE + SPAN_AFTER) / 60 * PPM
        self.hadj = Gtk.Adjustment(value=0, lower=0, upper=total, step_increment=60, page_increment=600, page_size=600)
        # the time ruler along the top, scrolled together with every row by one shared adjustment
        ruler_row = Gtk.Box()
        ruler_row.append(Gtk.Box(width_request=CARD_W + 34))
        self.ruler = Gtk.Fixed()
        self.ruler.set_size_request(int(total), 22)
        ruler_row.append(Gtk.ScrolledWindow(hadjustment=self.hadj, child=self.ruler, hexpand=True, hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                            vscrollbar_policy=Gtk.PolicyType.EXTERNAL))
        box.append(ruler_row)

        self.store = Gio.ListStore(item_type=ChannelItem)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        lv = Gtk.ListView(model=Gtk.NoSelection(model=self.store), factory=factory)
        lv.add_css_class("rich-list")
        box.append(Gtk.ScrolledWindow(child=lv, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        bar_row = Gtk.Box()
        bar_row.append(Gtk.Box(width_request=CARD_W + 34))
        bar_row.append(Gtk.Scrollbar(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.hadj, hexpand=True))
        box.append(bar_row)
        return box

    # ---- rows -----------------------------------------------------------------------------------------------
    def _setup(self, factory, li) -> None:
        row = Gtk.Box(spacing=2)
        card = Gtk.Box(spacing=8, width_request=CARD_W, margin_start=4)
        num = Gtk.Label(width_chars=4, xalign=1, css_classes=["dim-label", "numeric"])
        logo = Gtk.Image(pixel_size=26, valign=Gtk.Align.CENTER, width_request=40)
        name = Gtk.Label(xalign=0, ellipsize=3, hexpand=True, css_classes=["heading"])
        for w in (num, logo, name):
            card.append(w)
        hit = Gtk.GestureClick()
        hit.connect("pressed", lambda g, n, x, y, row=row: self._row_click(row, n))
        card.add_controller(hit)
        star = Gtk.Button(icon_name="non-starred-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Favourite")
        star.add_css_class("flat")
        star.add_css_class("circular")
        star.connect("clicked", lambda b, row=row: self._toggle_fav(row.cid))
        fixed = Gtk.Fixed()
        fixed.set_size_request(int(self.hadj.get_upper()), ROW_H)
        strip = Gtk.ScrolledWindow(hadjustment=self.hadj, child=fixed, hexpand=True, hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                   vscrollbar_policy=Gtk.PolicyType.EXTERNAL, height_request=ROW_H)
        for w in (card, star, strip):
            row.append(w)
        row.card, row.num, row.logo, row.name, row.star, row.fixed, row.cid = card, num, logo, name, star, fixed, ""
        li.set_child(row)

    def _bind(self, factory, li) -> None:
        row, r = li.get_child(), li.get_item().row
        row.cid = r["cid"]
        row.num.set_text(str(r["num"] or ""))
        row.name.set_text(r["name"])
        row.logo.clear()
        if r["logo"]:
            thumbs.get(r["logo"], lambda path, row=row, cid=r["cid"]: show_logo(row.logo, path) if row.cid == cid else None)
        row.star.set_icon_name("starred-symbolic" if r["fav"] else "non-starred-symbolic")
        if r["cid"] == self.sel:
            row.card.add_css_class("live-sel")
        else:
            row.card.remove_css_class("live-sel")
        while (c := row.fixed.get_first_child()):
            row.fixed.remove(c)
        now = time.time()
        end = self.gstart + SPAN_BEFORE + SPAN_AFTER
        progs = self.model.programmes(r["cid"], self.gstart, end) if r["guide"] else []
        if not progs:
            lbl = Gtk.Label(label="No guide for this channel", xalign=0, css_classes=["dim-label"], margin_start=8, margin_top=14)
            row.fixed.put(lbl, max(0, (now - self.gstart) / 60 * PPM), 0)
            return
        for p in progs:
            a, b = max(p.start, self.gstart), min(p.end, end)
            if b <= a:
                continue
            w = max(10, int((b - a) / 60 * PPM) - 3)
            btn = Gtk.Button(label=p.title or "—", tooltip_text=f"{clock(p.start)}–{clock(p.end)}  {p.title}")
            btn.set_size_request(w, ROW_H - 8)
            lab = btn.get_child()
            lab.set_xalign(0)
            lab.set_ellipsize(3)
            btn.add_css_class("flat")
            if p.start <= now < p.end:
                btn.add_css_class("suggested-action")
                btn.remove_css_class("flat")
            btn.connect("clicked", lambda _b, cid=r["cid"], p=p: self.select(cid, p))
            row.fixed.put(btn, int((a - self.gstart) / 60 * PPM), 4)

    def _row_click(self, row, n_press: int) -> None:
        self.select(row.cid)
        if n_press >= 2:
            self.model.watch(row.cid)

    # ---- state -----------------------------------------------------------------------------------------------
    def opened(self) -> None:
        self.model.start()
        self._changed()

    def _changed(self) -> None:
        if not self._pending:
            self._pending = True
            GLib.idle_add(self._refresh)

    def _refresh(self) -> bool:
        self._pending = False
        m = self.model
        self.status.set_text(m.status_line())
        self.spinner.set_spinning(m.busy)
        self.spinner.set_visible(m.busy)
        if not self.get_mapped():
            return False
        st = m.store
        if not st.channels:
            self.stack.set_visible_child_name("empty" if not m.busy else "main")
            if not m.busy:
                return False
        self.stack.set_visible_child_name("main")
        sig = (len(st.channels), len(st.epg_of), st.channels_at, st.epg_at, len(st.favourites) if self.group == iptv.FAV else 0)
        if sig != self._sig:
            self._sig = sig
            self._set_groups()
            self._reload()
            if not self._started and st.channels:
                self._started = True
                self.gstart = int((time.time() - SPAN_BEFORE) // 1800) * 1800.0
                self._ruler()
                cid = m.last or (st.channels[0].id if st.channels else "")
                if cid:
                    self.select(cid, play=m.autoplay)
                GLib.idle_add(self.scroll_to_now)
        return False

    def _set_groups(self) -> None:
        self._groups = self.model.groups()
        self._setting = True
        self.drop.set_model(Gtk.StringList.new([f"{lbl} ({n})" for _k, lbl, n in self._groups]))
        keys = [k for k, _l, _n in self._groups]
        self.drop.set_selected(keys.index(self.group) if self.group in keys else 0)
        self._setting = False

    def _group_chosen(self, *_) -> None:
        if getattr(self, "_setting", False):
            return
        i = self.drop.get_selected()
        if 0 <= i < len(self._groups) and self._groups[i][0] != self.group:
            self.group = self._groups[i][0]
            self._reload()

    def _search_changed(self, entry) -> None:
        self.query = entry.get_text()
        self._reload()

    def _reload(self) -> None:
        rows = self.model.channels(self.group, self.query)
        self.pos = {r["cid"]: i for i, r in enumerate(rows)}
        self.store.remove_all()
        self.store.splice(0, 0, [ChannelItem(r) for r in rows])

    def _ruler(self) -> None:
        while (c := self.ruler.get_first_child()):
            self.ruler.remove(c)
        t = self.gstart
        while t < self.gstart + SPAN_BEFORE + SPAN_AFTER:
            lbl = Gtk.Label(label=clock(t), css_classes=["caption", "dim-label"])
            self.ruler.put(lbl, int((t - self.gstart) / 60 * PPM) + 4, 2)
            t += 1800

    def scroll_to_now(self) -> bool:
        x = (time.time() - self.gstart) / 60 * PPM - 60
        self.hadj.set_value(max(0, x))
        return False

    def scroll_to_time(self, t: float) -> None:
        """The guide's left edge a little before `t`."""
        self.hadj.set_value(max(0, (t - self.gstart) / 60 * PPM - PPM * 12))

    def scroll_to_tonight(self) -> None:
        d = datetime.now().replace(hour=20, minute=0, second=0, microsecond=0)
        if d.timestamp() < time.time() + 1800:
            d += timedelta(days=1)
        self.scroll_to_time(d.timestamp())

    def scroll_to_tomorrow_morning(self) -> None:
        self.scroll_to_time((datetime.now().replace(hour=7, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp())

    def _toggle_fav(self, cid: str) -> None:
        if not cid:
            return
        self.model.store.toggle_favourite(cid)
        if self.group == iptv.FAV or cid == self.sel:
            self.s_fav.set_active(self.model.store.is_favourite(cid))
        i = self.pos.get(cid)
        if self.group == iptv.FAV:
            self._set_groups()
            self._reload()
        elif i is not None:
            self.store.get_item(i).row["fav"] = self.model.store.is_favourite(cid)
            self.store.items_changed(i, 1, 1)

    # ---- the channel on show ---------------------------------------------------------------------------------------
    def select(self, cid: str, prog=None, play: bool = True) -> None:
        old = self.sel
        self.sel, self.sel_prog = cid, prog
        for c in (old, cid):                                    # only the rows that change look different
            i = self.pos.get(c)
            if i is not None:
                self.store.items_changed(i, 1, 1)
        r = self.model.channel(cid)
        if not r:
            return
        self.s_num.set_text(str(r["num"] or ""))
        self.s_name.set_text(r["name"])
        self.s_fav.set_active(r["fav"])
        self.s_logo.clear()
        if r["logo"]:
            thumbs.get(r["logo"], lambda path: show_logo(self.s_logo, path) if self.sel == cid else None)
        cur, nxt = self.model.store.now_next(cid)
        p = prog or cur
        if p:
            self.s_now.set_text(f"{clock(p.start)}–{clock(p.end)}  {p.title}")
            self.s_desc.set_text(p.desc or "")
            now = time.time()
            self.s_bar.set_visible(p.start <= now < p.end)
            if p.end > p.start:
                self.s_bar.set_fraction(max(0.0, min(1.0, (now - p.start) / (p.end - p.start))))
        else:
            self.s_now.set_text(r["group"] or "Live")
            self.s_desc.set_text("")
            self.s_bar.set_visible(False)
        self.s_next.set_text(f"Next  {clock(nxt.start)}  {nxt.title}" if nxt and not prog else "")
        if play:
            self.start_preview(cid)

    # ---- the small live picture --------------------------------------------------------------------------------------
    def start_preview(self, cid: str) -> None:
        self.stop_preview()
        try:
            item = self.model.make_item(cid)
        except RuntimeError as e:
            self.win.toast(str(e))
            return
        self.model.remember(cid)
        self.cid = cid
        media = self.media = Gtk.MediaFile.new_for_input_stream(item.stream)
        media.connect("notify::error", lambda m, _p: self.win.toast(f"Can’t play {item.title}: {m.get_error().message}") if m.get_error() else None)
        self.picture.set_paintable(media)
        self.cover.set_visible(False)
        media.set_playing(True)

    def hand_over(self, cid: str):
        """The preview's picture, if it is this channel, for the full-size player to carry on with (no pause, no new connection)."""
        if self.media is None or self.cid != cid:
            return None
        media, self.media = self.media, None
        self.picture.set_paintable(None)
        return media

    def take_back(self, cid: str, media) -> None:
        self.stop_preview()
        self.cid, self.media = cid, media
        self.picture.set_paintable(media)
        self.cover.set_visible(False)
        media.set_playing(True)

    def stop_preview(self) -> None:
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
            self.media = None
        self.picture.set_paintable(None)
        self.cover.set_visible(True)

    # ---- playlists ------------------------------------------------------------------------------------------------------
    def playlists(self) -> None:
        m = self.model
        win = Adw.Window(transient_for=self.win, modal=True, default_width=560, default_height=640, title="Live TV Playlists")
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        have = Adw.PreferencesGroup(title="Your playlists")
        if m.playlists():
            for i, p in enumerate(m.playlists()):
                row = Adw.ActionRow(title=GLib.markup_escape_text(p["name"] or "Playlist"), subtitle=GLib.markup_escape_text(p["url"]))
                rm = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
                rm.add_css_class("destructive-action")
                rm.connect("clicked", lambda _b, i=i: (m.remove_playlist(i), win.close()))
                row.add_suffix(rm)
                have.add(row)
        else:
            have.set_description("None yet.")
        page.add(have)

        new = Adw.PreferencesGroup(title="Add a playlist",
                                   description="Many playlists name their own guide, so the guide link can stay empty. "
                                               "Channels are matched to the guide by their tvg-id, then by name.")
        name = Adw.EntryRow(title="Name")
        url = Adw.EntryRow(title="Playlist link or file (.m3u)")
        epg = Adw.EntryRow(title="Guide link or file (XMLTV, optional)")

        def choose(entry, label, pattern):
            dlg = Gtk.FileDialog(title=label)
            flt = Gtk.FileFilter()
            flt.set_name(label)
            for pat in pattern:
                flt.add_pattern(pat)
            fl = Gio.ListStore(item_type=Gtk.FileFilter)
            fl.append(flt)
            dlg.set_filters(fl)

            def done(d, res):
                try:
                    f = d.open_finish(res)
                except GLib.Error:
                    return
                if f.get_path():
                    entry.set_text(f.get_path())
            dlg.open(win, None, done)
        for entry, label, pats in ((url, "Choose an M3U playlist", ("*.m3u", "*.m3u8")), (epg, "Choose an XMLTV guide", ("*.xml", "*.xml.gz"))):
            b = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Choose a file…")
            b.add_css_class("flat")
            b.connect("clicked", lambda _b, e=entry, l=label, p=pats: choose(e, l, p))
            entry.add_suffix(b)
        for w in (name, url, epg):
            new.add(w)
        page.add(new)

        add = Gtk.Button(label="Add Playlist", halign=Gtk.Align.CENTER, margin_top=6)
        add.add_css_class("suggested-action")
        add.add_css_class("pill")
        add.connect("clicked", lambda *_: (m.add_playlist(name.get_text(), url.get_text(), epg.get_text()), win.close()) if url.get_text().strip() else None)
        box = Adw.PreferencesGroup()
        box.add(add)
        page.add(box)
        tv.set_content(page)
        win.set_content(tv)
        win.present()
