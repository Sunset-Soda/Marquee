"""Twitch: sign in once and see the channels you follow, live ones first; click one to watch it. While you watch, the channel is kept
on disk so you can pause, drag back and jump to Live, and a commercial break plays as its own piece before the channel. The same
as the Qt page (qml/TwitchPage.qml)."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import thumbs
from .livestream import open_stream
from .ytmusic_page import label, set_cover

TILE_W = 250
_css_done = False
QUALITIES = ("best", "1080", "720", "480", "360")


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .tw-pic { background: alpha(currentColor, 0.1); border-radius: 6px; }
        .tw-round { background: alpha(currentColor, 0.1); border-radius: 9999px; }
        .tw-badge { background: rgba(0,0,0,0.8); border-radius: 4px; padding: 1px 6px; margin: 6px; }
        .tw-badge label { color: white; font-size: 0.85em; }
        .tw-stage { background: black; }
        .tw-top { background: linear-gradient(to bottom, rgba(0,0,0,0.8), rgba(0,0,0,0)); padding: 8px; }
        .tw-top label { color: white; }
        .tw-bar { background: rgba(20,20,24,0.88); padding: 2px 10px; }
        .tw-bar button { min-height: 24px; min-width: 24px; padding: 2px 8px; }
        .tw-bar dropdown button { padding: 0 8px; }
        .tw-bar scale { min-height: 20px; }
        .tw-bar label { color: white; }
        .tw-bar button { color: white; }
        .tw-white { color: white; }
        .tw-code { font-size: 2.2em; font-weight: bold; letter-spacing: 4px; }
        .tw-card { background: alpha(currentColor, 0.08); border-radius: 8px; padding: 12px; }
        button.tw-tile { padding: 4px; border-radius: 8px; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def compact(n: int) -> str:
    return f"{n / 1000:.{0 if n >= 10000 else 1}f}K" if n >= 1000 else str(n)


def fmt_len(s: float) -> str:
    s = max(0, round(s))
    return f"{s // 60}:{s % 60:02d}"


def fmt_behind(s: float) -> str:
    s = round(s)
    return f"-{s // 60}:{s % 60:02d}"


def picture(url: str, w: int, h: int) -> Gtk.Picture:
    """A picture at a fixed size, cropped to fill it, that fills in once downloaded."""
    pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, overflow=Gtk.Overflow.HIDDEN, halign=Gtk.Align.START)
    pic.set_size_request(w, h)
    pic.add_css_class("tw-pic")

    def show(path: str) -> None:
        try:
            with open(path, "rb") as f:
                pic.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(f.read())))
        except (GLib.Error, OSError):
            pass
    thumbs.get(url, show)
    return pic


def avatar(url: str, size: int) -> Gtk.Image:
    img = Gtk.Image(pixel_size=size, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN)
    img.set_size_request(size, size)
    img.add_css_class("tw-round")
    set_cover(img, url)
    return img


class TwitchPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model = win.twitch
        self.phase = "browse"                      # browse | loading | playing
        self.media: Gtk.MediaFile | None = None
        self.muted = False
        self.volume = 1.0
        self.show_settings = not self.model.signed_in and self.model.store.client_id == ""
        self.error_note = ""
        self._sig = None
        self._building = False
        # what is playing
        self.dvr: dict = {"alive": False}
        self.in_ad = False
        self.opens = 0
        self.part_start = 0.0
        self.vod_mode = False
        self.vod_offset = 0.0
        self.vod_total = 0.0
        self.starting_vod = False
        self.scrubbing = False
        self._scrub_id = 0
        self.reconnects = 0
        self.still_for = 0
        self.last_pos = -1.0
        self.pos_moved = False
        self.paused_at = 0.0
        self.model.listeners.append(self._changed)
        self.model.events.append(self._event)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_browse(), "browse")
        self.stack.add_named(self._build_watch(), "watch")
        self.set_child(self.stack)
        self._changed()
        GLib.timeout_add_seconds(1, self._tick_second)
        GLib.timeout_add_seconds(3, self._tick_stall)
        GLib.timeout_add_seconds(60, self._tick_minute)

    # =============================== browsing ===============================
    def _build_browse(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.user_box = Gtk.Box(spacing=8)
        self.user_pic = avatar("", 28)
        self.user_name = label("", bold=True)
        self.user_box.append(self.user_pic)
        self.user_box.append(self.user_name)
        header.pack_start(self.user_box)
        self.chan = Gtk.SearchEntry(placeholder_text="Watch any channel: type its name or paste a twitch.tv link", hexpand=True)
        self.chan.connect("activate", lambda *_: self._watch_typed())
        header.set_title_widget(Adw.Clamp(maximum_size=560, child=self.chan))
        self.cog = Gtk.ToggleButton(icon_name="emblem-system-symbolic", tooltip_text="Twitch settings", active=self.show_settings)
        self.cog.connect("toggled", self._cog)
        header.pack_end(self.cog)
        self.list_btn = Gtk.Button(tooltip_text="Show as a list")
        self.list_btn.connect("clicked", lambda *_: self.model.set_option("list_view", not self.model.store.list_view))
        header.pack_end(self.list_btn)
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh who is live")
        self.refresh_btn.connect("clicked", lambda *_: self.model.refresh(force=True))
        header.pack_end(self.refresh_btn)
        go = Gtk.Button(label="Watch", css_classes=["suggested-action"])
        go.connect("clicked", lambda *_: self._watch_typed())
        header.pack_end(go)
        view.add_top_bar(header)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=16, margin_start=14, margin_end=14)
        self.err_lab = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        body.append(self.err_lab)
        body.append(self._build_settings())

        self.channels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.filter = Gtk.SearchEntry()
        self.filter.connect("search-changed", lambda *_: self._changed())
        self.channels.append(self.filter)
        head = Gtk.Box(spacing=8)
        self.live_head = Gtk.Label(xalign=0, css_classes=["title-4"])
        self.live_count = Gtk.Label(css_classes=["dim-label"])
        self.spin = Gtk.Spinner()
        head.append(self.live_head)
        head.append(self.live_count)
        head.append(self.spin)
        self.channels.append(head)
        self.live_empty = Gtk.Label(xalign=0, css_classes=["dim-label"])
        self.channels.append(self.live_empty)
        self.live_holder = Gtk.Box()
        self.channels.append(self.live_holder)
        off_head = Gtk.Box(spacing=8)
        self.off_head = Gtk.Label(label="Offline", xalign=0, css_classes=["title-4"])
        self.off_count = Gtk.Label(css_classes=["dim-label"])
        off_head.append(self.off_head)
        off_head.append(self.off_count)
        self.off_head_box = off_head
        self.channels.append(off_head)
        self.off_holder = Gtk.Box()
        self.channels.append(self.off_holder)
        body.append(self.channels)
        scroller.set_child(body)
        view.set_content(scroller)
        return view

    def _build_settings(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.settings = box
        self.setup_text = Gtk.Label(xalign=0, wrap=True, selectable=True, label=(
            "To sign in, Twitch needs a free developer application of your own (this is how every app that uses Twitch’s login works):\n"
            "1. Go to dev.twitch.tv/console and sign in.\n"
            "2. Press “Register Your Application”. Any name; OAuth Redirect URL: http://localhost; Category: Other; Client Type: Public.\n"
            "3. Copy its Client ID into the box below, then press Sign in."))
        box.append(self.setup_text)

        account = Adw.PreferencesGroup()
        self.cid = Adw.EntryRow(title="Client ID", show_apply_button=True)
        self.cid.connect("apply", lambda r: self.model.set_client_id(r.get_text()))
        self.cid.connect("changed", lambda r: self.sign_in_btn.set_sensitive(bool(r.get_text().strip())))
        self.sign_in_btn = Gtk.Button(label="Sign in with Twitch", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        self.sign_in_btn.connect("clicked", self._sign_in)
        self.sign_out_btn = Gtk.Button(label="Sign out", valign=Gtk.Align.CENTER)
        self.sign_out_btn.connect("clicked", lambda *_: self.model.sign_out())
        self.cid.add_suffix(self.sign_in_btn)
        self.cid.add_suffix(self.sign_out_btn)
        account.add(self.cid)
        box.append(account)

        # the code to type at twitch.com/activate
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["tw-card"], visible=False)
        self.code_card = card
        self.code_intro = Gtk.Label(wrap=True, xalign=0.5, justify=Gtk.Justification.CENTER)
        self.code_lab = Gtk.Label(css_classes=["tw-code"], selectable=True)
        btns = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.open_btn = Gtk.Button(label="Open the page")
        self.open_btn.connect("clicked", self._open_login_page)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.model.cancel_sign_in())
        btns.append(self.open_btn)
        btns.append(cancel)
        wait = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        wait.append(Gtk.Spinner(spinning=True))
        wait.append(Gtk.Label(label="Waiting for you to authorise…", css_classes=["dim-label"]))
        for w in (self.code_intro, self.code_lab, btns, wait):
            card.append(w)
        box.append(card)

        opts = Adw.PreferencesGroup()
        self.opts = opts
        self.adfree = Adw.SwitchRow(title="Ad-free mode (off: normal Twitch, with ads)", subtitle=(
            "Twitch puts ads into the video itself. When this is on, Marquee asks for the stream through the proxy below. "
            "That depends on someone else’s server, is against Twitch’s terms, and can stop working at any time; when it does, "
            "Marquee plays the normal stream instead and says so. Marquee doesn’t supply a proxy: put the address of one in a place where Twitch doesn’t show ads."))
        self.adfree.connect("notify::active", lambda r, _p: self._opt("adfree", r.get_active()))
        opts.add(self.adfree)
        self.proxy = Adw.EntryRow(title="Proxy (http://address:port)", show_apply_button=True)
        self.proxy.connect("apply", lambda r: self.model.set_option("proxy", r.get_text().strip()))
        opts.add(self.proxy)
        self.browser = Adw.SwitchRow(title="Use my browser’s Twitch login", subtitle="For Turbo or a channel subscription")
        self.browser.connect("notify::active", lambda r, _p: self._opt("browser_login", r.get_active()))
        opts.add(self.browser)
        self.quality = Adw.ComboRow(title="Picture size", model=Gtk.StringList.new(["Best", "1080p", "720p", "480p", "360p"]))
        self.quality.connect("notify::selected", self._quality_chosen)
        opts.add(self.quality)
        box.append(opts)
        return box

    def _opt(self, name: str, value) -> None:
        if not self._building:
            self.model.set_option(name, value)

    def _quality_chosen(self, row, _p) -> None:
        if not self._building:
            self.model.set_quality(QUALITIES[row.get_selected()])

    def _cog(self, btn) -> None:
        self.show_settings = btn.get_active()
        self._changed()

    def _sign_in(self, *_) -> None:
        self.model.set_client_id(self.cid.get_text())
        self.model.sign_in()

    def _open_login_page(self, *_) -> None:
        url = (self.model.login or {}).get("url", "")
        if url:
            Gio.AppInfo.launch_default_for_uri(url if url.startswith("http") else "https://" + url, None)

    def _watch_typed(self) -> None:
        text = self.chan.get_text()
        if text.strip():
            self.chan.set_text("")
            self.watch(text)

    # ---- keeping the page in step with the model -------------------------------------------------------
    def opened(self) -> None:
        if self.model.signed_in:
            self.model.refresh()

    def _tick_minute(self) -> bool:
        if self.get_mapped() and self.phase == "browse" and self.model.signed_in:
            self.model.refresh()
        return True

    def _changed(self) -> None:
        m = self.model
        s = m.store
        self._building = True
        try:
            setup = not m.signed_in
            self.user_box.set_visible(m.signed_in)
            self.user_name.set_text(s.user.get("name", ""))
            if getattr(self, "_user_img", None) != s.user.get("image", ""):
                self._user_img = s.user.get("image", "")
                set_cover(self.user_pic, self._user_img)
            self.list_btn.set_icon_name("view-list-symbolic" if s.list_view else "view-grid-symbolic")
            self.list_btn.set_tooltip_text("Show as tiles" if s.list_view else "Show as a list")
            self.list_btn.set_visible(m.signed_in)
            self.refresh_btn.set_visible(m.signed_in)
            self.refresh_btn.set_sensitive(not m.busy)
            self.spin.set_spinning(m.busy)
            self.spin.set_visible(m.busy)
            self.err_lab.set_text(m.error or self.error_note)
            self.err_lab.set_visible(bool(m.error or self.error_note))
            self.settings.set_visible(self.show_settings or setup)
            self.setup_text.set_visible(setup)
            if getattr(self, "_cid_synced", None) != s.client_id:        # only when the saved value changed, never over what is being typed
                self._cid_synced = s.client_id
                self.cid.set_text(s.client_id)
            self.sign_in_btn.set_visible(setup and m.login is None)
            self.sign_in_btn.set_sensitive(bool(self.cid.get_text().strip()))
            self.sign_out_btn.set_visible(m.signed_in)
            self.code_card.set_visible(m.login is not None)
            if m.login:
                url = m.login.get("url", "")
                self.code_intro.set_text(f"Type this code at {url} and press Authorize:")
                self.code_lab.set_text(m.login.get("user_code", ""))
                self.open_btn.set_label(f"Open {url}")
            self.opts.set_visible(not setup)
            self.adfree.set_active(s.adfree)
            if getattr(self, "_proxy_synced", None) != s.proxy:
                self._proxy_synced = s.proxy
                self.proxy.set_text(s.proxy)
            self.proxy.set_sensitive(s.adfree)
            self.browser.set_active(s.browser_login)
            self.browser.set_sensitive(m.has_browser)
            self.browser.set_subtitle("For Turbo or a channel subscription" if m.has_browser else
                                      "Choose your browser in the YouTube settings first; this uses the same one.")
            self.quality.set_selected(QUALITIES.index(s.quality) if s.quality in QUALITIES else 0)
            self.channels.set_visible(m.signed_in)
            if m.signed_in:
                self._fill_channels()
            self._refresh_watch()
        finally:
            self._building = False

    def _fill_channels(self) -> None:
        m = self.model
        needle = self.filter.get_text().strip().lower()
        total = len(m.live) + len(m.offline)
        self.filter.set_visible(total > 8)
        self.filter.set_placeholder_text(f"Search the channels you follow ({total})")
        live = [c for c in m.live if not needle or needle in c["name"].lower() or needle in c["login"] or needle in (c.get("game") or "").lower()]
        off = [c for c in m.offline if not needle or needle in c["name"].lower() or needle in c["login"]]
        as_list = m.store.list_view
        sig = (tuple((c["login"], c["viewers"], c["title"], c.get("game")) for c in live), tuple(c["login"] for c in off), as_list, needle)
        self.live_head.set_text("Live now")
        self.live_count.set_text(f"({len(live)})" if live else "")
        self.live_empty.set_visible(not live and not m.busy)
        self.live_empty.set_text("No live channel matches." if needle else "None of the channels you follow is live right now.")
        self.off_head_box.set_visible(bool(off))
        self.off_count.set_text(f"({len(off)})")
        if sig == self._sig:
            return
        self._sig = sig
        for holder in (self.live_holder, self.off_holder):
            while holder.get_first_child():
                holder.remove(holder.get_first_child())
        self.live_holder.append(self._live_list(live) if as_list else self._live_tiles(live))
        self.off_holder.append(self._off_list(off) if as_list else self._off_tiles(off))

    def _flow(self) -> Gtk.FlowBox:
        return Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, hexpand=True, valign=Gtk.Align.START,
                           row_spacing=10, column_spacing=10, min_children_per_line=1, max_children_per_line=8)

    def _live_tiles(self, live: list[dict]) -> Gtk.Widget:
        flow = self._flow()
        for c in live:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            ov = Gtk.Overlay()
            ov.set_child(picture(c["thumb"], TILE_W, TILE_W * 9 // 16))
            badge = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.END, css_classes=["tw-badge"])
            badge.append(Gtk.Label(label="● " + compact(c["viewers"])))
            ov.add_overlay(badge)
            col.append(ov)
            col.append(label(c["name"], bold=True))
            col.append(label(c["title"]))
            col.append(label(c.get("game", ""), "dim-label", "caption"))
            col.set_size_request(TILE_W, -1)
            flow.append(self._tile(col, c["login"]))
        return flow

    def _tile(self, child: Gtk.Widget, login: str) -> Gtk.Button:
        b = Gtk.Button(child=child, halign=Gtk.Align.START, valign=Gtk.Align.START)
        b.add_css_class("flat")
        b.add_css_class("tw-tile")
        b.connect("clicked", lambda *_: self.watch(login))
        return b

    def _live_list(self, live: list[dict]) -> Gtk.Widget:
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"], hexpand=True)
        for c in live:
            row = Gtk.ListBoxRow(activatable=True)
            line = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
            line.append(picture(c["thumb"], 128, 72))
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
            col.append(label(c["name"], bold=True))
            col.append(label(c["title"]))
            col.append(label(c.get("game", ""), "dim-label", "caption"))
            line.append(col)
            line.append(Gtk.Label(label=f"● {compact(c['viewers'])} watching", css_classes=["error"], valign=Gtk.Align.CENTER))
            row.set_child(line)
            row.login = c["login"]
            lst.append(row)
        lst.connect("row-activated", lambda _l, r: self.watch(r.login))
        return lst

    def _off_tiles(self, off: list[dict]) -> Gtk.Widget:
        flow = self._flow()
        for c in off:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, opacity=0.8)
            col.append(avatar(c.get("image", ""), 48))
            lab = label(c["name"], "caption")
            lab.set_xalign(0.5)
            col.append(lab)
            col.set_size_request(80, -1)
            flow.append(self._tile(col, c["login"]))
        return flow

    def _off_list(self, off: list[dict]) -> Gtk.Widget:
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"], hexpand=True)
        for c in off:
            row = Gtk.ListBoxRow(activatable=True)
            line = Gtk.Box(spacing=12, margin_top=4, margin_bottom=4, margin_start=8, margin_end=8)
            line.append(avatar(c.get("image", ""), 32))
            lab = label(c["name"])
            lab.set_hexpand(True)
            line.append(lab)
            line.append(Gtk.Label(label="Offline", css_classes=["dim-label", "caption"]))
            row.set_child(line)
            row.login = c["login"]
            lst.append(row)
        lst.connect("row-activated", lambda _l, r: self.watch(r.login))
        return lst

    # =============================== watching ===============================
    def _build_watch(self) -> Gtk.Widget:
        ov = Gtk.Overlay(css_classes=["tw-stage"])
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True, vexpand=True)
        ov.set_child(self.picture)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self.toggle_play())
        self.picture.add_controller(click)

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, can_target=False)
        self.load_spin = Gtk.Spinner(width_request=40, height_request=40, css_classes=["tw-white"])
        self.load_lab = Gtk.Label(css_classes=["tw-white"], opacity=0.8)
        loading.append(self.load_spin)
        loading.append(self.load_lab)
        self.loading = loading
        ov.add_overlay(loading)

        top = Gtk.Box(spacing=8, valign=Gtk.Align.START, halign=Gtk.Align.FILL, css_classes=["tw-top"])
        back = Gtk.Button(label="Back", icon_name="go-previous-symbolic")
        back.connect("clicked", lambda *_: self.leave())
        top.append(back)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.w_chan = label("", "tw-white", bold=True)
        self.w_title = label("", "tw-white", "caption")
        col.append(self.w_chan)
        col.append(self.w_title)
        top.append(col)
        self.w_height = Gtk.Label(css_classes=["tw-white"], opacity=0.8)
        top.append(self.w_height)
        ov.add_overlay(top)

        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.END, halign=Gtk.Align.FILL, css_classes=["tw-bar"])
        self.bar = bar
        self.note = Gtk.Label(xalign=0, wrap=True, opacity=0.85)
        bar.append(self.note)
        # one slim row: play, drag back through what has been kept, Live, picture size, volume
        row = Gtk.Box(spacing=8)
        self.play_btn = Gtk.Button(icon_name="media-playback-pause-symbolic", css_classes=["flat", "circular"])
        self.play_btn.connect("clicked", lambda *_: self.toggle_play())
        row.append(self.play_btn)
        self.rew_left = Gtk.Label(width_chars=6, xalign=0)
        self.rew = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.rew.set_hexpand(True)
        self.rew.set_draw_value(False)
        self.rew.connect("change-value", self._rew_moved)
        self.rew_right = Gtk.Label(css_classes=["caption"])
        self.start_btn = Gtk.Button(label="⏮ From the start", css_classes=["flat"], tooltip_text="Go back to where this broadcast began, using the saved copy Twitch keeps of it")
        self.start_btn.connect("clicked", self._from_start)
        self.rew_parts = (self.rew_left, self.rew, self.rew_right)
        for w in self.rew_parts:
            row.append(w)
        self.spacer = Gtk.Box(hexpand=True)
        row.append(self.spacer)
        row.append(self.start_btn)
        self.live_btn = Gtk.Button(label="● Live", tooltip_text="Jump back to the live broadcast")
        self.live_btn.connect("clicked", lambda *_: self.jump_live())
        row.append(self.live_btn)
        self.q_box = Gtk.DropDown(model=Gtk.StringList.new(["Best"]), valign=Gtk.Align.CENTER)
        self.q_box.connect("notify::selected", self._q_chosen)
        row.append(self.q_box)
        self.mute_btn = Gtk.Button(icon_name="audio-volume-high-symbolic", css_classes=["flat", "circular"])
        self.mute_btn.connect("clicked", lambda *_: self.toggle_mute())
        row.append(self.mute_btn)
        self.vol = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.05)
        self.vol.set_value(1.0)
        self.vol.set_draw_value(False)
        self.vol.set_size_request(90, -1)
        self.vol.connect("value-changed", self._vol_changed)
        row.append(self.vol)
        bar.append(row)
        ov.add_overlay(bar)
        return ov

    # ---- opening and leaving ----------------------------------------------------------------------------
    def _reset_watch(self) -> None:
        self.still_for = 0
        self.last_pos = -1.0
        self.pos_moved = False

    def watch(self, text: str) -> None:
        self.vod_mode = self.starting_vod = False
        self._reset_watch()
        self.win.music.stop()                       # one sound at a time
        self._drop_media()
        self.error_note = ""
        self.phase = "loading"
        self.model.play(text)
        self._changed()

    def leave(self) -> None:
        self.vod_mode = self.starting_vod = False
        self.reconnects = 0
        self._drop_media()
        self.model.stop()
        self.phase = "browse"
        self._changed()
        self.model.refresh()

    def pause(self) -> None:
        if self.media:
            self.media.set_playing(False)
        self._refresh_watch()

    def shutdown(self) -> None:
        self._drop_media()
        self.model.stop_recording()

    def _drop_media(self) -> None:
        m, self.media = self.media, None
        self.picture.set_paintable(None)
        if m is not None:
            m.set_playing(False)
            m.clear()                               # closes the pipe, which ends the fetch behind it

    def _open(self, url: str) -> None:
        """Play a stream address from its start (the player is given a fresh pipe each time: a live stream can't be seeked)."""
        self._drop_media()
        self.opens += 1
        try:
            media = Gtk.MediaFile.new_for_input_stream(open_stream(f"{url}{'&' if '?' in url else '?'}n={self.opens}"))
        except Exception as e:
            self._failed(str(e))
            return
        self.media = media
        media.set_muted(self.muted)
        media.set_volume(self.volume)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", lambda m, _p: m.get_error() and m is self.media and self._failed(m.get_error().message))
        self.picture.set_paintable(media)
        media.set_playing(True)

    def _failed(self, message: str) -> None:
        print(f"marquee: twitch: player error: {message}", flush=True)
        if self.phase == "playing":
            self.phase = "browse"
            self._drop_media()
            self.model.stop()
        self.error_note = f"This channel could not be played. {message}"
        self._changed()

    def _event(self, name: str, *args) -> None:
        if name == "stream":
            if self.phase != "loading":
                return
            self.in_ad = bool(self.model.stream.get("startsInAd"))
            self.sync_part()
            self._open(self.model.stream["adUrl"] if self.in_ad else self.model.stream["url"])
            self.phase = "playing"
            self._changed()
        elif name == "failed":
            if self.phase == "loading":
                self.phase = "browse"
                self._changed()
        elif name == "vod":
            url, offset, total = args
            self.starting_vod = False
            self._reset_watch()
            self.in_ad = False
            self.vod_mode, self.vod_offset, self.vod_total = True, offset, total
            print(f"marquee: twitch: opening the saved broadcast at {offset:.0f}s of {total:.0f}s", flush=True)
            self._open(url)
            self._refresh_watch()
        elif name == "vodfailed":
            self.starting_vod = False
            self.win.toast(args[0])
            self._refresh_watch()

    # ---- the stream's own clock -------------------------------------------------------------------------
    def position(self) -> float:
        """Seconds since the piece now playing began (each is opened from its start)."""
        return self.media.get_timestamp() / 1_000_000 if self.media is not None else 0.0

    def playing(self) -> bool:
        return bool(self.media and self.media.get_playing())

    @property
    def offline(self) -> bool:
        return bool(self.dvr.get("alive") and self.dvr.get("ended"))

    @property
    def at_end(self) -> bool:
        return self.offline and bool(self.media and self.media.get_ended())

    @property
    def behind(self) -> float:
        d = self.dvr
        return max(0.0, d["live"] - (self.part_start + self.position())) if d.get("alive") else 0.0

    @property
    def slider_to(self) -> float:
        return max(1.0, self.vod_total) if self.vod_mode else max(1.0, self.dvr.get("live", 0) - self.dvr.get("oldest", 0))

    @property
    def slider_at(self) -> float:
        if self.vod_mode:
            return min(self.slider_to, self.vod_offset + self.position())
        return max(0.0, self.slider_to - self.behind)

    @property
    def away_from_live(self) -> bool:
        return self.vod_mode or self.behind > 10

    def sync_part(self) -> None:
        st = self.model.dvr_status()
        self.dvr = st
        self.part_start = (st["adStart"] if self.in_ad else st["floor"]) if st.get("alive") else 0.0

    def open_main(self, back: float) -> None:
        """Play the channel from `back` seconds behind live (0 = live); a break that falls there plays first."""
        self._reset_watch()
        self.vod_mode = False
        self.in_ad = self.model.seek_back(back)
        self.sync_part()
        print(f"marquee: twitch: opening at {back:.0f}s behind live" + (" (break)" if self.in_ad else ""), flush=True)
        self._open(self.model.stream["adUrl"] if self.in_ad else self.model.stream["url"])
        self._refresh_watch()

    def jump_live(self) -> None:
        if self.offline:
            return
        self.vod_mode = False
        if self.dvr.get("alive"):
            self.open_main(0)
        else:
            self.watch(self.model.channel)

    def seek_to(self, v: float) -> None:
        if self.vod_mode:
            self.model.vod_open(v)
            return
        back = self.slider_to - v
        self.open_main(0 if back < 8 else back)

    def toggle_play(self) -> None:
        if self.phase != "playing" or not self.media:
            return
        if self.at_end:
            self.open_main(self.slider_to)                  # played to the end: start again from the beginning of the recording
            return
        if self.media.get_playing():
            self.media.set_playing(False)
            self.paused_at = GLib.get_monotonic_time() / 1e6
        else:
            long_pause = self.paused_at and GLib.get_monotonic_time() / 1e6 - self.paused_at > 15
            self.paused_at = 0.0
            if long_pause and not self.dvr.get("alive") and not self.vod_mode:
                print("marquee: twitch: resumed after a pause; going back to live", flush=True)
                self.watch(self.model.channel)
                return
            self.media.set_playing(True)
        self._refresh_watch()

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.media:
            self.media.set_muted(self.muted)
        self._refresh_watch()

    def _vol_changed(self, scale) -> None:
        self.volume = scale.get_value()
        if self.media:
            self.media.set_volume(self.volume)
        self._refresh_watch()

    def media_toggle(self) -> None:
        self.toggle_play()

    # ---- a break ends, the channel goes offline, the stream stalls ------------------------------------
    def _ended(self, media, _p) -> None:
        if media is not self.media or not media.get_ended() or self.phase != "playing":
            return
        m = self.model
        if not self.vod_mode and (self.in_ad or m.ad_pending()):
            # the channel has reached a commercial break (play it in full), or the break is over (back to the channel)
            self._reset_watch()
            if self.in_ad:
                print("marquee: twitch: the commercial break is over; back to the channel", flush=True)
                self.in_ad = False
                m.advance()
                self.sync_part()
                self._open(m.stream["url"])
            else:
                print("marquee: twitch: a commercial break is next; playing it", flush=True)
                self.in_ad = True
                self.sync_part()
                self._open(m.stream["adUrl"])
            return
        if not self.vod_mode:
            self.dvr = m.dvr_status()
            if self.dvr.get("alive") and self.dvr.get("ended"):
                print("marquee: twitch: the channel is offline; the recording stays so it can be replayed", flush=True)
                self._refresh_watch()
                return
        self.reconnect("the stream ended")

    def reconnect(self, why: str) -> None:
        m = self.model
        if self.reconnects >= 5:
            self.error_note = "The stream keeps stalling. Press Back and try again in a moment."
            self.leave()
            return
        self.reconnects += 1
        self.in_ad = False
        self._reset_watch()
        m.probe(why)
        if self.vod_mode and self.reconnects <= 3:
            print(f"marquee: twitch: {why}; reopening the saved broadcast where it was ({self.reconnects})", flush=True)
            m.vod_open(self.vod_offset + self.position())
        elif self.reconnects <= 3 and m.stream.get("url") and self.dvr.get("alive"):
            print(f"marquee: twitch: {why}; reopening where it was ({self.reconnects})", flush=True)
            b = self.behind
            self.open_main(0 if b < 6 else b)
        elif self.reconnects <= 3 and m.stream.get("url"):
            # the same stream address again: by now the commercial break has left its playlist, so it carries on with the channel
            print(f"marquee: twitch: {why}; reopening the stream ({self.reconnects})", flush=True)
            self._open(m.stream["url"])
        else:
            print(f"marquee: twitch: {why}; getting a fresh stream ({self.reconnects})", flush=True)
            keep = self.reconnects
            self.watch(m.channel)
            self.reconnects = keep

    def _tick_second(self) -> bool:
        if self.phase == "playing" and not self.scrubbing:
            was = self.offline
            self.dvr = self.model.dvr_status()
            if not was and self.offline:
                self.win.toast("This channel went offline. You can still replay what was recorded.")
            self._refresh_watch()
        return True

    def _tick_stall(self) -> bool:
        """When playback is meant to be running but the clock has not moved for a few seconds, ask for the stream again."""
        if self.phase != "playing" or not self.media:
            return True
        pos = self.position()
        if self.playing() and self.pos_moved:
            if pos == self.last_pos:
                self.still_for += 1
            else:
                self.still_for = 0
                if pos > 60:
                    self.reconnects = 0
        else:
            self.still_for = 0
        if self.last_pos >= 0 and pos != self.last_pos and pos > 0:
            self.pos_moved = True
        self.last_pos = pos
        if self.still_for >= 2:
            self.still_for = 0
            self.reconnect(f"playback stalled at {pos:.0f}s")
        return True

    # ---- the play bar -----------------------------------------------------------------------------------
    def _from_start(self, *_) -> None:
        self.starting_vod = True
        self.model.vod_open(0)
        self._refresh_watch()

    def _rew_moved(self, scale, _scroll, value) -> bool:
        self.scrubbing = True
        self._scrub_value = value
        self._scrub_id += 1
        mine = self._scrub_id
        self._set_rew_labels(value)

        def done():
            if mine != self._scrub_id:
                return False
            self.scrubbing = False
            if abs(self._scrub_value - self.slider_at) > 3:
                print(f"marquee: twitch: slider released at {self._scrub_value:.0f} of {self.slider_to:.0f} (was {self.slider_at:.0f})", flush=True)
                self.seek_to(self._scrub_value)
            self._refresh_watch()
            return False
        GLib.timeout_add(450, done)                     # a drag is over when it has stopped moving for a moment
        return False

    def _set_rew_labels(self, value: float) -> None:
        if self.vod_mode:
            self.rew_left.set_text(fmt_len(value))
        else:
            self.rew_left.set_text(fmt_behind(self.slider_to - value))

    def _q_chosen(self, box, _p) -> None:
        if self._building:
            return
        i = box.get_selected()
        hs = self.model.stream.get("heights") or []
        self.model.set_quality("best" if i == 0 or i - 1 >= len(hs) else str(hs[i - 1]))
        self.watch(self.model.channel)

    def _refresh_watch(self) -> None:
        m = self.model
        st = m.stream
        watching = self.phase != "browse"
        self.stack.set_visible_child_name("watch" if watching else "browse")
        if not watching:
            return
        self.loading.set_visible(self.phase == "loading")
        self.load_spin.set_spinning(self.phase == "loading")
        self.load_lab.set_text(f"Opening {m.channel}…" + ("  (ad-free mode may take a few seconds longer)" if m.store.adfree else ""))
        self.w_chan.set_text(m.channel)
        self.w_title.set_text(st.get("title", ""))
        self.w_height.set_text(f"{st['height']}p" if st.get("height") else "")
        playing = self.phase == "playing"
        self.bar.set_visible(playing)
        if not playing:
            return
        note = st.get("note") or ("Ad-free route in use." if st.get("adfree") else "")
        self.note.set_text(note)
        self.note.set_visible(bool(note))
        d = self.dvr
        show_rew = self.vod_mode or (d.get("alive") and d["live"] - d["oldest"] > 6)
        for w in self.rew_parts:
            w.set_visible(bool(show_rew))
        self.spacer.set_visible(not show_rew)
        if show_rew:
            to = self.slider_to
            self.rew.set_range(0, to)
            if not self.scrubbing:
                self.rew.set_value(self.slider_at)
                if self.vod_mode:
                    self.rew_left.set_text(fmt_len(self.slider_at))
                else:
                    self.rew_left.set_text(fmt_behind(self.behind) if self.behind > 10 else ("End" if self.offline else "Live"))
            self.rew_right.set_text(f"{fmt_len(self.vod_total)} saved" if self.vod_mode else
                                    f"{fmt_len(d['live'] - d['oldest'])} recorded" + (" · offline" if self.offline else ""))
        self.start_btn.set_visible(not self.vod_mode and bool(m.vod))
        self.start_btn.set_sensitive(not self.starting_vod)
        self.start_btn.set_label("Fetching…" if self.starting_vod else "⏮ From the start")
        self.play_btn.set_icon_name("media-playback-pause-symbolic" if self.playing() else "media-playback-start-symbolic")
        self.live_btn.set_label("Offline" if self.offline else "● Live")
        self.live_btn.set_sensitive(not self.offline)
        if not self.offline and (not self.playing() or self.away_from_live):
            self.live_btn.add_css_class("suggested-action")
        else:
            self.live_btn.remove_css_class("suggested-action")
        self.mute_btn.set_icon_name("audio-volume-muted-symbolic" if self.muted or self.volume == 0 else "audio-volume-high-symbolic")
        hs = st.get("heights") or []
        names = ["Best"] + [f"{h}p" for h in hs]
        cur = [self.q_box.get_model().get_string(i) for i in range(self.q_box.get_model().get_n_items())]
        self._building = True
        try:
            if cur != names:
                self.q_box.set_model(Gtk.StringList.new(names))
            q = m.store.quality
            i = hs.index(int(q)) + 1 if q.isdigit() and int(q) in hs else 0
            if self.q_box.get_selected() != i:
                self.q_box.set_selected(i)
        finally:
            self._building = False
