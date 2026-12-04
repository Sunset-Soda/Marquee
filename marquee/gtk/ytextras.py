"""What the Qt player has for YouTube videos, in the GTK player: the playlist beside the picture (Q), the Info panel with the
description, chapters and comments (I), the picture-quality menu, SponsorBlock skipping and Add to Playlist."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from ..core import sponsorblock
from ..core import youtube as yt
from . import thumbs
from .thumbpic import ThumbPic


class YtExtras:
    def __init__(self, page):
        self.page = page
        self.win = page.win
        self.vid = ""
        self.parts: list = []
        self.skipped: set = set()
        self.comments: dict[str, dict] = {}
        self.kind = ""                                  # which panel is open: "", "list" or "info"
        self._quiet = False
        self._syncing = False

        # ---- the buttons in the control bar
        self.list_btn = Gtk.ToggleButton(label="Playlist", visible=False, valign=Gtk.Align.CENTER, css_classes=["flat"],
                                         tooltip_text="The rest of this playlist (Q)")
        self.list_btn.connect("toggled", lambda b: self._toggled(b, "list"))
        self.info_btn = Gtk.ToggleButton(label="Info", visible=False, valign=Gtk.Align.CENTER, css_classes=["flat"],
                                         tooltip_text="Description, chapters and comments (I)")
        self.info_btn.connect("toggled", lambda b: self._toggled(b, "info"))
        self.add_btn = Gtk.Button(label="Add to Playlist", visible=False, valign=Gtk.Align.CENTER, css_classes=["flat"],
                                  tooltip_text="Add to one of your playlists")
        self.add_btn.connect("clicked", self._add)
        self.quality = Gtk.DropDown(model=Gtk.StringList.new(["Auto"]), visible=False, valign=Gtk.Align.CENTER, tooltip_text="Video quality")
        self.quality.connect("notify::selected", self._quality_chosen)
        self.keys: list[str] = ["auto"]

        # ---- the side panel
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=360, css_classes=["background"])
        self.revealer = Gtk.Revealer(child=self.panel, transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT, reveal_child=False,
                                     halign=Gtk.Align.END, valign=Gtk.Align.FILL, visible=False)
        GLib.timeout_add(250, self._sponsor_tick)

    # ---- a video opens ------------------------------------------------------------------------------------------
    def load(self, item) -> None:
        vid = getattr(item, "video_id", "")
        yt_vid = bool(vid) and not getattr(item, "live", False) and not getattr(item, "ytlive", False) and hasattr(item, "captions")
        same = yt_vid and vid == self.vid
        self.vid = vid if yt_vid else ""
        for w in (self.info_btn, self.add_btn, self.quality):
            w.set_visible(yt_vid)
        if not yt_vid:
            self.list_btn.set_visible(False)
            self.parts = []
            self.show("")
            return
        self._queue_button()
        self._fill_quality(item)
        if not same:
            self.parts, self.skipped = [], set()
            if self.win.lib.prefs.get("sponsorblock", True):
                self._load_sponsor(vid)
        if self.kind:
            self.show(self.kind, force=True)

    # ---- quality ---------------------------------------------------------------------------------------------
    def _fill_quality(self, item) -> None:
        levels = sorted({int(l["res"] if isinstance(l, dict) else l) for l in getattr(item, "levels", [])}, reverse=True)
        self.keys = ["auto"] + [str(r) for r in levels]
        names = [f"Auto · {getattr(item, 'res', 360)}p"] + [f"{r}p" for r in levels]
        want = self.win.yt.store.quality
        self._quiet = True
        self.quality.set_model(Gtk.StringList.new(names))
        self.quality.set_selected(self.keys.index(want) if want in self.keys else 0)
        self._quiet = False

    def _quality_chosen(self, *_a) -> None:
        if self._quiet or not self.vid:
            return
        q = self.keys[self.quality.get_selected()] if self.quality.get_selected() < len(self.keys) else "auto"
        if q == self.win.yt.store.quality:
            return
        self.win.yt.reopen(self.page, q)

    # ---- add to playlist ------------------------------------------------------------------------------------------
    def _add(self, btn) -> None:
        it = self.page.item
        known = self.win.yt.known.get(self.vid) or {"id": self.vid, "title": it.title, "channel": getattr(it, "channel", ""),
                                                   "thumb": f"https://i.ytimg.com/vi/{self.vid}/mqdefault.jpg"}
        self.win.youtube_page.add_menu(btn, known)

    # ---- SponsorBlock -----------------------------------------------------------------------------------------------
    def _load_sponsor(self, vid: str) -> None:
        cats = self.win.lib.prefs.get("sponsor_categories")
        cats = [c for c in cats if c in sponsorblock.CATEGORIES] if isinstance(cats, list) else list(sponsorblock.DEFAULT)

        def work():
            got = sponsorblock.merge(sponsorblock.segments(vid, cats))
            print(f"marquee: sponsorblock {vid}: {len(got)} part(s) to skip", flush=True)
            GLib.idle_add(self._sponsor_ready, vid, [(a, b, sponsorblock.CATEGORIES.get(c, c)) for a, b, c in got])
        threading.Thread(target=work, daemon=True).start()

    def _sponsor_ready(self, vid: str, parts) -> bool:
        if vid == self.vid:
            self.parts, self.skipped = parts, set()
        return False

    def _sponsor_tick(self) -> bool:
        m = self.page.media
        if not self.parts or m is None or not m.is_prepared() or not self.win.lib.prefs.get("sponsorblock", True):
            return True
        t = m.get_timestamp() / 1e6
        for i, (a, b, label) in enumerate(self.parts):
            if a <= t < b - 0.3 and i not in self.skipped:
                self.skipped.add(i)                       # seeking back into it later (to watch it on purpose) isn't undone
                m.seek(int(b * 1e6))
                self.win.toast(f"Skipped: {label}")
                break
        return True

    # ---- the panels ---------------------------------------------------------------------------------------------------
    def _toggled(self, btn, kind: str) -> None:
        if not self._syncing:
            self.show(kind if btn.get_active() else "")

    def toggle(self, kind: str) -> None:
        if not self.vid or (kind == "list" and not self.list_btn.get_visible()):
            return
        self.show("" if self.kind == kind else kind)

    def show(self, kind: str, force: bool = False) -> None:
        if kind == self.kind and not force:
            return
        self.kind = kind
        self._syncing = True
        for btn, k in ((self.list_btn, "list"), (self.info_btn, "info")):
            btn.set_active(kind == k)
        self._syncing = False
        child = self.panel.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.panel.remove(child)
            child = nxt
        if not kind:
            self.revealer.set_reveal_child(False)
            GLib.timeout_add(300, lambda: (self.revealer.set_visible(bool(self.kind)), False)[1])
            return
        # the picture runs under the title bar and the control bar, so keep the panel (and its close button) clear of both
        self.revealer.set_margin_top(max(self.page.header.get_height(), 47))
        self.revealer.set_margin_bottom(max(self.page.controls.get_height(), 90))
        self.revealer.set_visible(True)
        (self._build_list if kind == "list" else self._build_info)()
        self.revealer.set_reveal_child(True)

    def _header(self, title: str, sub: str = "") -> Gtk.Widget:
        row = Gtk.Box(spacing=6, margin_top=8, margin_bottom=6, margin_start=12, margin_end=6)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        text.append(Gtk.Label(label=title, xalign=0, ellipsize=3, css_classes=["heading"]))
        if sub:
            text.append(Gtk.Label(label=sub, xalign=0, css_classes=["dim-label", "caption"]))
        row.append(text)
        close = Gtk.Button(icon_name="window-close-symbolic", css_classes=["flat", "circular"], valign=Gtk.Align.CENTER, tooltip_text="Close (Esc)")
        close.connect("clicked", lambda *_: self.show(""))
        row.append(close)
        return row

    # ---- playlist ----------------------------------------------------------------------------------------------------------
    def _queue(self) -> list[str]:
        q = self.win.yt.queue
        return q if self.vid in q else []

    def _queue_button(self) -> None:
        q = self._queue()
        self.list_btn.set_visible(bool(q))
        if q:
            self.list_btn.set_label(f"Playlist  {q.index(self.vid) + 1} / {len(q)}")
        elif self.kind == "list":
            self.show("")

    def _build_list(self) -> None:
        q = self._queue()
        pl = self.win.yt.playlist
        title = pl.get("title") if pl and {x["id"] for x in pl.get("videos", [])} >= set(q) else ""
        at = q.index(self.vid) if self.vid in q else 0
        self.panel.append(self._header(title or "Playlist", f"Playing {at + 1} of {len(q)}"))
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["navigation-sidebar"])
        current = None
        for n, vid in enumerate(q):
            v = self.win.yt.known.get(vid, {"id": vid})
            row = Gtk.ListBoxRow()
            box = Gtk.Box(spacing=10, margin_top=4, margin_bottom=4, margin_start=8, margin_end=8)
            pic = ThumbPic(96, 54)
            pic.add_css_class("yt-thumb")
            thumbs.fill(pic, v.get("thumb") or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg")
            box.append(pic)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
            col.append(Gtk.Label(label=v.get("title") or vid, xalign=0, wrap=True, lines=2, ellipsize=3, max_width_chars=26,
                                 css_classes=["heading"] if vid == self.vid else []))
            if v.get("channel"):
                col.append(Gtk.Label(label=v["channel"], xalign=0, ellipsize=3, css_classes=["dim-label", "caption"]))
            box.append(col)
            if vid == self.vid:
                box.append(Gtk.Image(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER))
                current = row
            row.set_child(box)
            row.vid = vid
            lst.append(row)
        lst.connect("row-activated", self._play_row)
        sc = Gtk.ScrolledWindow(child=lst, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.panel.append(sc)
        if current is not None:
            GLib.idle_add(lambda: (sc.get_vadjustment().set_value(max(0, current.get_allocation().y - 120)), False)[1])

    def _play_row(self, _lst, row) -> None:
        if row.vid != self.vid:
            self.win.toast("Getting the video…")
            self.win.yt.play(row.vid, then=self.page.load)

    # ---- info ----------------------------------------------------------------------------------------------------------------
    def _seek_link(self, _label, uri: str) -> bool:
        if uri.startswith("seek:"):
            try:
                self.page.seek_to_seconds(float(uri[5:]))
            except ValueError:
                pass
            return True
        return False                                        # real links open in the browser as usual

    def _markup(self, html: str) -> str:
        return html.replace("<br>", "\n")

    def _build_info(self) -> None:
        it = self.page.item
        bits = [b for b in (it.sub if hasattr(it, "sub") else "", f"{yt.short_count(it.views)} views" if getattr(it, "views", 0) else "",
                            getattr(it, "uploaded", "")) if b]
        self.panel.append(self._header(it.title, "  ·  ".join(bits)))
        stack = Gtk.Stack(vexpand=True)
        tabs = Gtk.Box(spacing=0, css_classes=["linked"], halign=Gtk.Align.CENTER, margin_bottom=6)
        chapters = list(getattr(it, "chapters", []))
        pages = (("desc", "Description"), ("chap", "Chapters" + (f" ({len(chapters)})" if chapters else "")), ("comm", "Comments"))
        first = None
        for key, label in pages:
            b = Gtk.ToggleButton(label=label, group=first)
            first = first or b
            b.connect("toggled", lambda b, key=key: b.get_active() and self._tab(stack, key))
            tabs.append(b)
        self.panel.append(tabs)
        first.set_active(True)

        # description
        d = Gtk.Label(label="", use_markup=True, wrap=True, xalign=0, yalign=0, selectable=True, margin_start=12, margin_end=12, margin_bottom=12)
        d.set_markup(self._markup(getattr(it, "desc", "")) or "<i>This video has no description.</i>")
        d.connect("activate-link", self._seek_link)
        dbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        dbox.append(d)
        sp = Gtk.CheckButton(label="Skip sponsors and self-promotion (SponsorBlock)", margin_start=12, margin_bottom=12,
                             active=bool(self.win.lib.prefs.get("sponsorblock", True)))
        sp.connect("toggled", self._set_sponsor)
        dbox.append(sp)
        stack.add_named(Gtk.ScrolledWindow(child=dbox, hscrollbar_policy=Gtk.PolicyType.NEVER), "desc")

        # chapters
        cl = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["navigation-sidebar"])
        for c in chapters:
            r = Gtk.ListBoxRow()
            h = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6, margin_start=12, margin_end=12)
            h.append(Gtk.Label(label=yt.clock(c["start"]), width_chars=6, xalign=0, css_classes=["accent", "numeric"]))
            h.append(Gtk.Label(label=c["title"], xalign=0, wrap=True, hexpand=True))
            r.set_child(h)
            r.start = c["start"]
            cl.append(r)
        cl.connect("row-activated", lambda _l, r: self.page.seek_to_seconds(r.start))
        if chapters:
            stack.add_named(Gtk.ScrolledWindow(child=cl, hscrollbar_policy=Gtk.PolicyType.NEVER), "chap")
        else:
            stack.add_named(Gtk.Label(label="This video has no chapters.", css_classes=["dim-label"], valign=Gtk.Align.START, margin_top=24), "chap")

        # comments
        self.comm_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=12, margin_end=12, margin_bottom=12)
        stack.add_named(Gtk.ScrolledWindow(child=self.comm_box, hscrollbar_policy=Gtk.PolicyType.NEVER), "comm")
        self.panel.append(stack)

    def _set_sponsor(self, b) -> None:
        self.win.lib.prefs["sponsorblock"] = b.get_active()
        self.win.lib.save()
        if b.get_active() and not self.parts and self.vid:
            self._load_sponsor(self.vid)

    def _tab(self, stack, key: str) -> None:
        stack.set_visible_child_name(key)
        if key == "comm":
            self._load_comments()

    def _load_comments(self) -> None:
        vid = self.vid
        st = self.comments.get(vid)
        if st is None:
            self.comments[vid] = {"state": "loading"}
            dlp = self.win.yt.dlp

            def work():
                try:
                    rows, err = dlp.comments(vid), ""
                except Exception as e:
                    rows, err = [], str(e)[:160] or "unknown error"
                GLib.idle_add(self._comments_done, vid, rows, err)
            threading.Thread(target=work, daemon=True).start()
        self._draw_comments()

    def _comments_done(self, vid: str, rows, err: str) -> bool:
        self.comments[vid] = {"state": "error" if err else "done", "rows": rows, "error": err}
        if vid == self.vid:
            self._draw_comments()
        return False

    def _draw_comments(self) -> None:
        box = getattr(self, "comm_box", None)
        if box is None or box.get_root() is None:
            return
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt
        st = self.comments.get(self.vid, {"state": "loading"})
        if st["state"] != "done" or not st["rows"]:
            text = (f"Couldn’t load comments: {st['error']}" if st["state"] == "error" else
                    "No comments (they may be turned off)." if st["state"] == "done" else "Loading comments…")
            box.append(Gtk.Label(label=text, wrap=True, css_classes=["dim-label"], margin_top=24))
            if st["state"] == "error":
                retry = Gtk.Button(label="Try again", halign=Gtk.Align.CENTER)
                retry.connect("clicked", lambda *_: (self.comments.pop(self.vid, None), self._load_comments()))
                box.append(retry)
            return
        for c in st["rows"]:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            head = Gtk.Box(spacing=8)
            head.append(Gtk.Label(label=("📌 " if c["pinned"] else "") + c["author"], xalign=0, ellipsize=3,
                                  css_classes=["heading", "accent" if not c["uploader"] else "warning"]))
            if c["ago"]:
                head.append(Gtk.Label(label=c["ago"], css_classes=["dim-label", "caption"]))
            if c["likes"]:
                head.append(Gtk.Label(label=f"👍 {yt.short_count(c['likes'])}", css_classes=["dim-label", "caption"], hexpand=True, xalign=1))
            card.append(head)
            body = Gtk.Label(use_markup=True, wrap=True, xalign=0, selectable=True)
            body.set_markup(self._markup(c["html"]))
            body.connect("activate-link", self._seek_link)
            card.append(body)
            box.append(card)
