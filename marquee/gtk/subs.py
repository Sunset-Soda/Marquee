"""Subtitles and captions for the GTK player, the same as the Qt version: subtitle files beside a video, ones added by hand, ones
stored inside it, and a YouTube video's captions. Marquee draws the text over the picture itself, so it works with any stream."""
from __future__ import annotations

import sys
import threading

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from ..core import opensubs, subsync, subtitles

SIZES = (0.035, 0.045, 0.06)          # of the picture's height: small, medium, large


def _log(msg: str) -> None:
    print(f"marquee: subtitles: {msg}", file=sys.stderr, flush=True)


_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string(".player-sub { background: rgba(0,0,0,0.72); color: white; border-radius: 6px; padding: 4px 12px; }")
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class Subtitles:
    def __init__(self, page):
        _css()
        self.page = page
        self.win = page.win
        self.item = None
        self.item_id = ""
        self.tracks: list = []
        self.sel = ""                          # the track on ("" = off): a subtitles.Track id, or a YouTube caption id like "s:en"
        self.last = ""
        self.note = ""
        self.timeline = None
        self.delay = 0.0
        self.scale = 1.0
        self.syncing = False
        self.cap_for = ""                      # YouTube: the video the caption on belongs to
        self.label = Gtk.Label(use_markup=True, wrap=True, wrap_mode=2, justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER,
                               valign=Gtk.Align.END, visible=False, can_target=False, css_classes=["player-sub"])
        self.popover = Gtk.Popover(autohide=True)
        self.popover.connect("show", lambda *_: self._build_menu())
        self.button = Gtk.MenuButton(label="CC", popover=self.popover, direction=Gtk.ArrowType.UP, visible=False, valign=Gtk.Align.CENTER,
                                     tooltip_text="Subtitles (C)", css_classes=["flat"])
        self._shown = ""
        GLib.timeout_add(100, self._tick)

    # ---- which kind of video ---------------------------------------------------------------------------
    @property
    def is_yt(self) -> bool:
        return bool(getattr(self.item, "video_id", "")) and not getattr(self.item, "live", False) and not getattr(self.item, "ytlive", False) \
            and hasattr(self.item, "captions")

    @property
    def is_local(self) -> bool:
        it = self.item
        return it is not None and isinstance(getattr(it, "media", None), str) and it.media == "video" and not getattr(it, "live", False) \
            and not hasattr(it, "captions")

    @property
    def size(self) -> int:
        return int(self.win.lib.prefs.get("sub_size", 1))

    # ---- a video opens ---------------------------------------------------------------------------------
    def load(self, item) -> None:
        keep = self.is_yt and item.id == self.item_id and self.sel      # the same YouTube video again (a sharper picture arrived): keep its captions
        self.item, self.item_id = item, getattr(item, "id", "")
        if not keep:
            self.tracks, self.sel, self.note, self.timeline, self.cap_for = [], "", "", None, ""
            self._show("")
        self.delay, self.scale = 0.0, 1.0
        self.button.set_visible(self.is_local or self.is_yt)
        if self.is_yt and not keep and self.win.yt.store.caption_lang:
            t = self._preferred_caption()
            if t and t.split(":", 1)[1].split("-")[0] == self.win.yt.store.caption_lang:
                self._pick_caption(t)
        if self.is_local:
            it = self.win.lib.by_id(item.id)
            if it is not None and it.exists:
                self.delay, self.scale = it.sub_delay, it.sub_scale
                self._open_local(it)

    def _open_local(self, it) -> None:
        item_id, path, extra, saved = it.id, it.path, list(it.sub_files), it.sub_sel

        def work():
            found = subtitles.tracks_for(path, extra)
            GLib.idle_add(self._found, item_id, found, subtitles.choose(found.tracks, saved))
        threading.Thread(target=work, daemon=True).start()

    def _found(self, item_id: str, found, sel: str) -> bool:
        if item_id != self.item_id:
            return False
        self.tracks = found.tracks
        self.note = ""
        if not found.tracks:
            if found.picture_only:
                self.note = "This file only has picture-based subtitles, which can’t be shown. Add an .srt file."
            elif found.no_ffmpeg:
                self.note = "No subtitle files found. Install ffmpeg to read subtitles stored inside video files."
        _log(f"opened {item_id}: tracks={[t.id for t in found.tracks]} chosen={sel!r}")
        it = self.win.lib.by_id(item_id)
        if not found.tracks and it and not it.sub_tried:
            creds = opensubs.load_credentials()
            if creds.ready and creds.auto:
                it.sub_tried = True
                self.win.lib.save()
                self.win.toast("No subtitles found. Looking online…")

                def fetch():
                    status, msg, _p = opensubs.fetch_for_item(self.win.lib, it, creds)
                    it.sub_tried = status == "none"
                    self.win.lib.save()
                    GLib.idle_add(self._fetched, item_id, status, msg)
                threading.Thread(target=fetch, daemon=True).start()
        self.sel = sel
        if sel:
            self.last = sel
            self._load_cues(item_id, sel)
        return False

    def _fetched(self, item_id: str, status: str, msg: str) -> bool:
        if status in ("ok", "error"):
            self.win.toast(msg)
        if status == "ok" and item_id == self.item_id:
            it = self.win.lib.by_id(item_id)
            if it:
                self._open_local(it)
        return False

    def _load_cues(self, item_id: str, track_id: str) -> None:
        it = self.win.lib.by_id(item_id)
        track = next((t for t in self.tracks if t.id == track_id), None)
        if not it or not track:
            return
        path = it.path

        def work():
            try:
                cues = subtitles.load(path, track)
            except Exception:
                cues = []
            GLib.idle_add(self._cues, item_id, track_id, cues)
        threading.Thread(target=work, daemon=True).start()

    def _cues(self, item_id: str, track_id: str, cues) -> bool:
        if item_id != self.item_id or track_id != self.sel:
            return False
        if not cues:
            self.win.toast("Couldn’t read subtitles from that track.")
            return False
        self.timeline = subtitles.Timeline(cues)
        it = self.win.lib.by_id(item_id)
        track = next((t for t in self.tracks if t.id == track_id), None)
        if it and subsync.wanted(it, track_id, self.win.lib.prefs, embedded=bool(track and track.stream >= 0)):
            self._sync(track_id, False)
        _log(f"showing {len(cues)} cues for {item_id} from {track_id!r}")
        return False

    # ---- choosing --------------------------------------------------------------------------------------
    def pick(self, track_id: str) -> None:
        self._show("")
        if self.is_yt:
            self._pick_caption(track_id)
            return
        if track_id:
            self.last = track_id
        self.sel = track_id
        self.timeline = None
        it = self.win.lib.by_id(self.item_id)
        if it:
            it.sub_sel = track_id or "off"
            self.win.lib.save()
        if track_id:
            self._load_cues(self.item_id, track_id)

    def toggle(self) -> None:
        """The C key."""
        if self.sel:
            self.pick("")
        elif self.is_yt:
            t = self._preferred_caption()
            if t:
                self.pick(t)
        elif self.last:
            self.pick(self.last)
        elif self.tracks:
            self.pick(self.tracks[0].id)

    def nudge(self, d: float) -> None:
        self.delay = round(self.delay + d, 1)
        it = self.win.lib.by_id(self.item_id)
        if it:
            it.sub_delay = self.delay
            self.win.lib.save()
        self._refresh_menu()

    def set_size(self, n: int) -> None:
        self.win.lib.prefs["sub_size"] = max(0, min(2, n))
        self.win.lib.save()
        self._shown = ""
        self._refresh_menu()

    def add_file(self) -> None:
        dlg = Gtk.FileDialog(title="Add Subtitle File")
        flt = Gtk.FileFilter(name="Subtitles (*.srt *.vtt *.ass *.ssa)")
        for ext in ("srt", "vtt", "ass", "ssa"):
            flt.add_suffix(ext)
        every = Gtk.FileFilter(name="All files")
        every.add_pattern("*")
        store = Gio.ListStore(item_type=Gtk.FileFilter)
        store.append(flt)
        store.append(every)
        dlg.set_filters(store)

        def done(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            path = f.get_path() or f.get_uri()
            it = self.win.lib.by_id(self.item_id)
            if not it or not path:
                return
            try:
                ok = bool(subtitles.parse_file(path))
            except OSError:
                ok = False
            if not ok:
                self.win.toast("Couldn’t read subtitles from that file. Use .srt, .vtt or .ass.")
                return
            if path not in it.sub_files:
                it.sub_files.append(path)
            it.sub_sel = "f:" + path
            self.win.lib.save()
            self._open_local(it)
        dlg.open(self.win, None, done)

    def _settings(self) -> None:
        from .preferences import open_preferences
        open_preferences(self.win, self.win.lib, "subtitles")

    def download(self) -> None:
        """Look for subtitles online now, whether or not the video already has some."""
        it = self.win.lib.by_id(self.item_id)
        if not it:
            return
        creds = opensubs.load_credentials()
        if not creds.ready:
            self.win.toast("Add an OpenSubtitles or Subdl API key in Subtitle Settings first.")
            return
        self.win.toast("Looking for subtitles…")
        item_id = it.id

        def work():
            status, msg, _p = opensubs.fetch_for_item(self.win.lib, it, creds)
            GLib.idle_add(self._downloaded, item_id, status, msg)
        threading.Thread(target=work, daemon=True).start()

    def _downloaded(self, item_id: str, status: str, msg: str) -> bool:
        self.win.toast(msg)
        if status == "ok" and item_id == self.item_id:
            it = self.win.lib.by_id(item_id)
            if it:
                self._open_local(it)
        return False

    def _sync(self, track_id: str, manual: bool) -> None:
        it = self.win.lib.by_id(self.item_id)
        if not it or not self.timeline or not subsync.available():
            if manual:
                self.win.toast("Automatic sync needs ffmpeg, which isn’t installed.")
            return
        if self.syncing:
            return
        self.syncing = True
        path, cues, item_id = it.path, list(self.timeline.cues), it.id
        if manual:
            self.win.toast("Syncing subtitles…")

        def work():
            try:
                res = subsync.sync(path, cues)
            except Exception as e:
                _log(f"sync failed: {e}")
                res = None
            GLib.idle_add(self._synced, item_id, track_id, res, manual)
        threading.Thread(target=work, daemon=True).start()

    def _synced(self, item_id: str, track_id: str, res, manual: bool) -> bool:
        self.syncing = False
        it = self.win.lib.by_id(item_id)
        if not it or item_id != self.item_id:
            return False
        subsync.apply(self.win.lib, it, track_id, res)
        if res is not None and res.changed:
            self.delay, self.scale = it.sub_delay, it.sub_scale
        if manual or (res is not None and res.changed):
            self.win.toast(subsync.describe(res))
        self._refresh_menu()
        return False

    # ---- YouTube captions ------------------------------------------------------------------------------
    def _preferred_caption(self) -> str:
        tracks = [t for t in getattr(self.item, "captions", []) if isinstance(t, dict)]
        want = self.win.yt.store.caption_lang
        pick = ([t for t in tracks if want and t["lang"].split("-")[0] == want and not t["auto"]]
                or [t for t in tracks if want and t["lang"].split("-")[0] == want] or tracks)
        return pick[0]["id"] if pick else ""

    def _pick_caption(self, track_id: str) -> None:
        if not track_id:
            self.sel, self.timeline, self.cap_for = "", None, ""
            return
        vid = self.item.video_id
        kind, _, lang = track_id.partition(":")
        self.sel, self.timeline, self.cap_for = track_id, None, vid
        self.win.yt.store.set_caption_lang(lang.split("-")[0])
        self.win.toast("Loading captions…")
        dlp = self.win.yt.dlp

        def work():
            try:
                cues = dlp.caption_cues(vid, lang, kind == "a")
                err = ""
            except Exception as e:
                cues, err = None, str(e)[:100] or "unknown error"
            GLib.idle_add(self._caption_done, vid, track_id, cues, err)
        threading.Thread(target=work, daemon=True).start()

    def _caption_done(self, vid: str, track_id: str, cues, err: str) -> bool:
        if vid != self.cap_for or track_id != self.sel:
            return False
        if cues is None or not cues:
            self.sel, self.cap_for = "", ""
            self.win.toast(f"Couldn’t load captions: {err or 'no text in that track'}")
            return False
        self.timeline = cues if hasattr(cues, "at") else subtitles.Timeline(cues)
        _log(f"captions: showing for {vid} from {track_id}")
        return False

    # ---- on the picture --------------------------------------------------------------------------------
    def _tick(self) -> bool:
        if not self.sel or self.timeline is None or self.page.media is None:
            self._show("")
            return True
        t = self.page.media.get_timestamp() / 1e6
        text = self.timeline.at(t, self.delay, self.scale) if self.is_local else self.timeline.at(t)
        self._show(text)
        return True

    def _show(self, text: str) -> None:
        h = self.page.picture.get_height() or 480
        key = f"{text}|{h // 10}|{self.size}"
        if key == self._shown:
            return
        self._shown = key
        if not text:
            self.label.set_visible(False)
            return
        px = max(15, h * SIZES[self.size])
        self.label.set_margin_bottom(int(h * 0.06))
        self.label.set_markup(f'<span size="{int(px * 0.75 * 1024)}">{subtitles.to_markup(text, "\n")}</span>')
        self.label.set_visible(True)

    # ---- the menu --------------------------------------------------------------------------------------
    def _refresh_menu(self) -> None:
        if self.popover.is_visible():
            self._build_menu()

    def _build_menu(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)

        def item(text: str, cb, checked: bool = False, enabled: bool = True) -> Gtk.Button:
            b = Gtk.Button(css_classes=["flat"], sensitive=enabled)
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Image(icon_name="object-select-symbolic", opacity=1.0 if checked else 0.0))
            row.append(Gtk.Label(label=text, xalign=0, hexpand=True))
            b.set_child(row)
            b.connect("clicked", lambda *_: cb())
            box.append(b)
            return b

        def pick(track_id: str):
            self.popover.popdown()
            self.pick(track_id)
        item("Off", lambda: pick(""), self.sel == "")
        if self.is_yt:
            caps = [t for t in getattr(self.item, "captions", []) if isinstance(t, dict)]
            for t in caps:
                item(t["label"], lambda tid=t["id"]: pick(tid), self.sel == t["id"])
            if not caps:
                item("No captions for this video", lambda: None, enabled=False)
        else:
            for t in self.tracks:
                item(t.label + ("  (in file)" if t.source == "embedded" else ""), lambda tid=t.id: pick(tid), self.sel == t.id)
            if not self.tracks:
                item(self.note or "No subtitles found", lambda: None, enabled=False)
            box.append(Gtk.Separator(margin_top=4, margin_bottom=4))
            item("Add Subtitle File…", lambda: (self.popover.popdown(), self.add_file()))
            item("Download Subtitles", lambda: (self.popover.popdown(), self.download()))
            item("Subtitle Settings…", lambda: (self.popover.popdown(), self._settings()))
            item("Sync Subtitles to the Speech", lambda: (self.popover.popdown(), self._sync(self.sel, True)), enabled=bool(self.sel))
            auto = bool(self.win.lib.prefs.get("sub_autosync", True))
            item("Sync Downloaded Subtitles Automatically", lambda: self._set_autosync(not auto), checked=auto)
            timing = Gtk.Box(spacing=4, margin_top=4, halign=Gtk.Align.CENTER)
            for label, d in (("−0.5", -0.5), ("−0.1", -0.1)):
                b = Gtk.Button(label=label, tooltip_text="Show earlier")
                b.connect("clicked", lambda *_, d=d: self.nudge(d))
                timing.append(b)
            timing.append(Gtk.Label(label=f"{self.delay:+.1f} s", width_chars=7))
            for label, d in (("+0.1", 0.1), ("+0.5", 0.5)):
                b = Gtk.Button(label=label, tooltip_text="Show later")
                b.connect("clicked", lambda *_, d=d: self.nudge(d))
                timing.append(b)
            box.append(timing)
        box.append(Gtk.Separator(margin_top=4, margin_bottom=4))
        sizes = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        sizes.append(Gtk.Label(label="Size", css_classes=["dim-label"]))
        for n, name in enumerate(("Small", "Medium", "Large")):
            b = Gtk.ToggleButton(label=name, active=self.size == n)
            b.connect("clicked", lambda _b, n=n: self.set_size(n))
            sizes.append(b)
        box.append(sizes)
        self.popover.set_child(box)

    def _set_autosync(self, on: bool) -> None:
        self.win.lib.prefs["sub_autosync"] = on
        self.win.lib.save()
        self._refresh_menu()
