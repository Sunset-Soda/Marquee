"""YouTube Shorts: one tall video at a time. Up and Down (or the mouse wheel, or the buttons) move between them. The next ones are
fetched while this one plays, so moving on is quick. The same as the Qt page."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .ytmusic_page import label

_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        .sh-stage { background: #101014; }
        .sh-shade { background: linear-gradient(to bottom, rgba(0,0,0,0), rgba(0,0,0,0.8)); }
        .sh-shade label { color: white; }
        progressbar.sh-bar trough { min-height: 4px; background: rgba(255,255,255,0.33); }
        progressbar.sh-bar progress { min-height: 4px; background: white; }
        .sh-side button { background: rgba(255,255,255,0.12); color: white; }
        .sh-text { color: white; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class ShortsPage(Adw.Bin):
    def __init__(self, win):
        super().__init__()
        _css()
        self.win = win
        self.model = win.shorts
        self.index = -1
        self.phase = "idle"                       # idle, loading, playing, error
        self.media: Gtk.MediaFile | None = None
        self.muted = False
        self.paused = False
        self.auto_next = bool(win.lib.prefs.get("shorts_autoscroll", True))
        self._gate = False
        self.model.listeners.append(self._list_changed)
        self.model.ready_listeners.append(self._ready)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.search = Gtk.SearchEntry(placeholder_text="Search Shorts, or paste a Shorts or channel link", hexpand=True)
        self.search.connect("activate", lambda *_: self._search())
        header.set_title_widget(Adw.Clamp(maximum_size=520, child=self.search))
        for_you = Gtk.Button(label="For you", tooltip_text="A mix of your subscriptions and new finds")
        for_you.connect("clicked", lambda *_: self.model.for_you())
        header.pack_end(for_you)
        self.auto = Gtk.ToggleButton(label="Auto-scroll", active=self.auto_next)
        self.auto.connect("toggled", self._auto_toggled)
        self._auto_tip()
        header.pack_end(self.auto)
        self.spinner = Gtk.Spinner()
        header.pack_start(self.spinner)
        view.add_top_bar(header)

        # the stage: a dark ground, the tall frame in the middle, the buttons beside it
        stage = Gtk.Overlay()
        stage.add_css_class("sh-stage")
        self.stage = stage
        row = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.FILL, spacing=14, vexpand=True)
        self.frame_box = Gtk.Overlay(vexpand=True)
        self.frame_box.set_size_request(270, -1)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True, vexpand=True)
        self.frame_box.set_child(self.picture)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self.toggle_pause())
        self.frame_box.add_controller(click)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL | Gtk.EventControllerScrollFlags.DISCRETE)
        wheel.connect("scroll", self._wheel)
        self.frame_box.add_controller(wheel)

        shade = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.END, halign=Gtk.Align.FILL, spacing=2,
                        margin_top=40, margin_bottom=0, margin_start=0, margin_end=0)
        shade.add_css_class("sh-shade")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=12, margin_end=12, margin_bottom=16, margin_top=30)
        self.channel_lab = label("", bold=True)
        self.title_lab = Gtk.Label(xalign=0, wrap=True, lines=3, ellipsize=Pango.EllipsizeMode.END, wrap_mode=Pango.WrapMode.WORD_CHAR)
        inner.append(self.channel_lab)
        inner.append(self.title_lab)
        shade.append(inner)
        self.shade = shade
        self.frame_box.add_overlay(shade)
        self.bar = Gtk.ProgressBar(valign=Gtk.Align.END, halign=Gtk.Align.FILL)
        self.bar.add_css_class("sh-bar")
        seek = Gtk.GestureClick()
        seek.connect("released", self._seek_click)
        self.bar.add_controller(seek)
        self.frame_box.add_overlay(self.bar)
        self.pause_icon = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=72, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                    css_classes=["sh-text"], visible=False, can_target=False)
        self.frame_box.add_overlay(self.pause_icon)
        self.spin = Gtk.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, width_request=40, height_request=40, can_target=False)
        self.frame_box.add_overlay(self.spin)
        self.note = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, margin_top=70, can_target=False, wrap=True,
                              justify=Gtk.Justification.CENTER, max_width_chars=28)
        self.note.add_css_class("sh-text")
        self.frame_box.add_overlay(self.note)
        row.append(self.frame_box)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        side.add_css_class("sh-side")

        def round_button(icon, tip, cb):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip)
            b.add_css_class("circular")
            b.connect("clicked", lambda *_: cb())
            side.append(b)
            return b
        self.up = round_button("go-up-symbolic", "Previous (Up)", self.previous)
        self.down = round_button("go-down-symbolic", "Next (Down)", self.next)
        self.mute = round_button("audio-volume-high-symbolic", "Mute (M)", self.toggle_mute)
        self.chan = round_button("avatar-default-symbolic", "More Shorts from this channel", self._channel)
        self.sim = round_button("view-list-symbolic", "More like this", self._similar)
        self.count = Gtk.Label(label="")
        self.count.add_css_class("sh-text")
        self.count.set_opacity(0.6)
        side.append(self.count)
        self.side = side
        row.append(side)
        stage.set_child(row)
        self.row = row

        self.hint = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, max_width_chars=36)
        self.hint.add_css_class("sh-text")
        stage.add_overlay(self.hint)
        self.label_lab = Gtk.Label(halign=Gtk.Align.START, valign=Gtk.Align.START, margin_start=12, margin_top=8, can_target=False)
        self.label_lab.add_css_class("sh-text")
        self.label_lab.set_opacity(0.6)
        stage.add_overlay(self.label_lab)
        view.set_content(stage)
        self.set_child(view)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        GLib.timeout_add(200, self._tick)
        self._refresh()

    # ---- coming and going -------------------------------------------------------------------------------
    def opened(self) -> None:
        self.win.music.stop()                          # Shorts and the music player don't share the sound
        self.win.pod.pause()
        if self.model.items:
            if self.media is None:
                self.show(max(0, self.index))             # first time, or back from another page: this Short again
            elif not self.paused:
                self.media.set_playing(True)
        else:
            self.model.for_you()

    def stop(self) -> None:
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
            self.media = None
            self.picture.set_paintable(None)
        self.phase = "idle" if self.index < 0 else "loading"
        self._refresh()

    # ---- the list ---------------------------------------------------------------------------------------
    @property
    def cur(self):
        items = self.model.items
        return items[self.index] if 0 <= self.index < len(items) else None

    def _search(self) -> None:
        self.model.search(self.search.get_text())
        self.search.get_root().set_focus(None)

    def _list_changed(self) -> None:
        self._refresh()

    def show(self, i: int) -> None:
        items = self.model.items
        if not 0 <= i < len(items):
            return
        self.index = i
        self.phase, self.paused = "loading", False
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
            self.media = None
            self.picture.set_paintable(None)
        it = items[i]
        if i >= len(items) - 3 and self.model.label.startswith("For you"):
            self.model.more()                          # keep it going: add new ones near the end
        self.model.drop_queue()                        # what was lined up for the old place is no longer wanted
        self.model.want(it["id"], it, now=True)
        self._refresh()

    def next(self) -> None:
        if self.index + 1 < len(self.model.items):
            self.show(self.index + 1)

    def previous(self) -> None:
        if self.index > 0:
            self.show(self.index - 1)

    def _look_ahead(self) -> None:
        items = self.model.items
        for k in range(1, 4):
            if self.index + k < len(items):
                it = items[self.index + k]
                self.model.want(it["id"], it, now=False)

    def _ready(self, vid: str, info, msg: str) -> None:
        if msg == "loaded":                            # a new list arrived: start at the first
            if self.model.items and self.get_mapped():
                self.show(0)
            return
        cur = self.cur
        if not cur or vid != cur["id"] or self.phase != "loading":
            return
        if not info:
            self.phase, self.error_text = "error", msg or "This Short could not be played."
            self._refresh()
            return
        self.begin(info)

    # ---- playing ----------------------------------------------------------------------------------------
    def begin(self, info: dict) -> None:
        try:
            media = Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(self.model.address(info)))
        except Exception as e:
            self.phase, self.error_text = "error", str(e)
            self._refresh()
            return
        self.media = media
        media.set_muted(self.muted)
        media.set_loop(False)                          # looping is done by hand in _ended (more reliable than the player's own)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", lambda m, _p: m.get_error() and self._failed(m.get_error().message))
        self.picture.set_paintable(media)
        media.set_playing(True)
        self.phase = "playing"
        if info.get("title"):
            self.title_lab.set_label(info["title"])
        if info.get("channel"):
            self.channel_lab.set_label(info["channel"])
        self._refresh()
        self._look_ahead()

    def _failed(self, msg: str) -> None:
        self.phase, self.error_text = "error", msg or "This Short could not be played."
        self._refresh()

    error_text = ""

    def _ended(self, media, _p) -> None:
        if not media.get_ended():
            return
        if self.auto_next:
            self.next()
        else:                                          # a Short loops until you move on
            def again():
                if self.media is media:
                    media.seek(0)
                    media.set_playing(True)
                return False
            GLib.idle_add(again)

    def toggle_pause(self) -> None:
        if self.phase != "playing" or not self.media:
            return
        self.paused = self.media.get_playing()
        self.media.set_playing(not self.paused)
        self._refresh()

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.media:
            self.media.set_muted(self.muted)
        self.mute.set_icon_name("audio-volume-muted-symbolic" if self.muted else "audio-volume-high-symbolic")

    def _auto_toggled(self, btn) -> None:
        self.auto_next = btn.get_active()
        self.win.lib.prefs["shorts_autoscroll"] = self.auto_next
        self.win.lib.save()
        self._auto_tip()

    def _auto_tip(self) -> None:
        self.auto.set_tooltip_text("On: the next Short starts as soon as one ends" if self.auto_next else "Off: each Short loops until you move on")

    def _channel(self) -> None:
        c = self.cur
        if c and c.get("channelId"):
            self.model.channel(c["channelId"], self.channel_lab.get_label())

    def _similar(self) -> None:
        if self.title_lab.get_label():
            self.model.similar(self.title_lab.get_label())

    def _seek_click(self, gesture, _n, x, _y) -> None:
        m = self.media
        w = self.bar.get_width()
        if m and m.is_prepared() and m.get_duration() > 0 and w > 0:
            m.seek(int(x / w * m.get_duration()))

    def _wheel(self, _c, _dx, dy) -> bool:
        if self._gate:
            return True
        self._gate = True
        GLib.timeout_add(450, lambda: setattr(self, "_gate", False) or False)
        if dy > 0:
            self.next()
        elif dy < 0:
            self.previous()
        return True

    def _key(self, _c, keyval, _code, _state) -> bool:
        if not self.get_mapped():
            return False
        focus = self.get_root().get_focus() if self.get_root() else None
        if isinstance(focus, (Gtk.Text, Gtk.Editable)):
            return False                                # typing in the search box
        if keyval in (Gdk.KEY_Down, Gdk.KEY_Page_Down, Gdk.KEY_j, Gdk.KEY_J):
            self.next()
        elif keyval in (Gdk.KEY_Up, Gdk.KEY_Page_Up, Gdk.KEY_k, Gdk.KEY_K):
            self.previous()
        elif keyval == Gdk.KEY_space:
            self.toggle_pause()
        elif keyval in (Gdk.KEY_m, Gdk.KEY_M):
            self.toggle_mute()
        else:
            return False
        return True

    # ---- what is shown ----------------------------------------------------------------------------------
    def _tick(self) -> bool:
        if not self.get_mapped():
            return True
        h = self.stage.get_height()                    # the tall frame: 9 by 16, as large as fits
        if h > 0:
            w = max(180, min(self.stage.get_width() - 90, int(h * 9 / 16)))
            if w != self.frame_box.get_size_request()[0]:
                self.frame_box.set_size_request(w, -1)
        m = self.media
        if m and m.is_prepared() and m.get_duration() > 0:
            self.bar.set_fraction(min(1.0, m.get_timestamp() / m.get_duration()))
        else:
            self.bar.set_fraction(0.0)
        self.spinner.set_spinning(self.model.busy)
        if self.phase == "loading":
            self.note.set_label(self.win.yt.note if hasattr(self.win.yt, "note") else "")
        return True

    def _refresh(self) -> None:
        m = self.model
        cur = self.cur
        has = cur is not None
        self.row.set_visible(has)
        self.hint.set_visible(not has)
        if not has:
            self.hint.set_label("Finding Shorts…" if m.busy else (m.error or "Search for Shorts, paste a link, or press For you."))
        self.label_lab.set_label(m.label)
        self.label_lab.set_visible(bool(m.label))
        self.spin.set_spinning(self.phase == "loading")
        self.spin.set_visible(self.phase == "loading")
        self.pause_icon.set_visible(self.paused and self.phase == "playing")
        self.note.set_visible(self.phase in ("loading", "error"))
        if self.phase == "error":
            self.note.set_label(f"{self.error_text}\nPress Down to try the next one.")
        elif self.phase != "loading":
            self.note.set_label("")
        if has:
            if self.phase == "loading":
                self.title_lab.set_label(cur.get("title", ""))
                self.channel_lab.set_label(cur.get("channel", ""))
            self.up.set_sensitive(self.index > 0)
            self.down.set_sensitive(self.index + 1 < len(m.items))
            self.chan.set_sensitive(bool(cur.get("channelId")))
            self.sim.set_sensitive(bool(self.title_lab.get_label()))
            self.count.set_label(f"{self.index + 1} / {len(m.items)}")
