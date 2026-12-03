"""Lyrics that follow the song, like the Qt version and Spotify. With timings the line being sung is bright and fills with white from
left to right as it is sung, the lines before it are lighter and the ones after dim, and the list scrolls smoothly to keep the line in
view (and leaves you alone for a few seconds when you scroll by hand). Click a line to jump to it. Without timings it is plain text."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango

_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        label.np-status { color: rgba(255,255,255,0.7); font-size: 16px; }
        label.lyr-plain { color: rgba(255,255,255,0.9); }
        label.lyr-dim { color: rgba(255,255,255,0.35); }
        label.lyr-sung { color: rgba(255,255,255,0.6); }
        label.lyr-bright { color: white; }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class Clip(Gtk.Widget):
    """Shows only the left part of its one child, so a bright copy of a line can be revealed as the line is sung."""
    __gtype_name__ = "MarqueeLyricClip"

    def __init__(self, child: Gtk.Widget):
        super().__init__()
        self.set_layout_manager(Gtk.BinLayout())
        child.set_parent(self)
        self.child = child
        self.reveal = 0                       # pixels from the left that are shown
        self.set_can_target(False)

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        if self.reveal > 0:
            snap.push_clip(Graphene.Rect().init(0, 0, self.reveal, self.get_height()))
            self.snapshot_child(self.child, snap)
            snap.pop()

    def do_dispose(self) -> None:
        self.child.unparent()


class LyricLine(Gtk.Overlay):
    """One line of lyrics: the dim text, and over it a white copy revealed from the left as the line is sung."""

    def __init__(self, text: str, px: int, synced: bool):
        super().__init__()
        self.synced = synced
        self.text = text or "♪"
        self.state = 0                      # 0 not yet, 1 sung, 2 being sung
        self.progress = 0.0
        self.base = self._label()
        self.base.add_css_class("lyr-" + ("plain" if not synced else "dim"))
        self.set_child(self.base)
        self.bright = None
        if synced:
            self.bright = self._label()
            self.bright.add_css_class("lyr-bright")
            self.clip = Clip(self.bright)
            self.add_overlay(self.clip)
        self.set_px(px)

    def _label(self) -> Gtk.Label:
        lab = Gtk.Label(label=self.text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, hexpand=True)
        lab.add_css_class("lyr")
        return lab

    def set_px(self, px: int) -> None:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_size_new_absolute(px * Pango.SCALE))
        attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        for lab in (self.base, self.bright):
            if lab:
                lab.set_attributes(attrs)

    def set_state(self, state: int, progress: float = 0.0) -> None:
        if state != self.state:
            self.state = state
            for c in ("lyr-dim", "lyr-sung"):
                self.base.remove_css_class(c)
            self.base.add_css_class("lyr-sung" if state == 1 else "lyr-dim")
            if state != 2:
                self.clip.reveal = 0
        if self.bright and state == 2:
            self.progress = progress
            width = self.base.get_layout().get_pixel_size()[0]          # the widest line, as in the Qt version
            self.clip.reveal = int(width * progress)
            self.clip.queue_draw()


class LyricsView(Gtk.Overlay):
    def __init__(self, on_seek):
        super().__init__()
        _css()
        self.on_seek = on_seek
        self.rows: list[dict] = []
        self.synced = False
        self.current = -1
        self.lines: list[LyricLine] = []
        self.held = False
        self._hold_id = 0
        self._anim = None
        self._px = 28
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_start=24, margin_end=24)
        self.scroll = Gtk.ScrolledWindow(child=self.box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, hexpand=True)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect("scroll", self._hand_scroll)
        self.scroll.add_controller(wheel)
        self.set_child(self.scroll)
        self.status = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, max_width_chars=30)
        self.status.add_css_class("np-status")
        self.add_overlay(self.status)
        self.connect("map", lambda *_: GLib.idle_add(self._after_map))

    def _after_map(self) -> bool:
        self._pad()
        self._centre(jump=True)
        return False

    def _pad(self) -> None:
        """Room above the first line and below the last, so every line can sit at the reading position."""
        h = self.scroll.get_height()
        if h > 0:
            self.box.set_margin_top(int(h * 0.35))
            self.box.set_margin_bottom(int(h * 0.55))
        px = int(max(18, min(36, self.scroll.get_width() / 17)))
        if px != self._px:
            self._px = px
            for ln in self.lines:
                ln.set_px(px)

    # ---- scrolling by hand ------------------------------------------------------------------------------
    def _hand_scroll(self, *_) -> bool:
        self.held = True                                   # the reader is scrolling: leave the view alone for a moment
        if self._anim:
            self._anim.skip()
        if self._hold_id:
            GLib.source_remove(self._hold_id)
        self._hold_id = GLib.timeout_add(3500, self._release)
        return False

    def _release(self) -> bool:
        self._hold_id, self.held = 0, False
        self._centre()
        return False

    # ---- the lines --------------------------------------------------------------------------------------
    def set_lyrics(self, rows: list[dict], synced: bool, status: str) -> None:
        if rows != self.rows or synced != self.synced:
            self.rows, self.synced, self.current = rows, synced, -1
            child = self.box.get_first_child()
            while child:
                nxt = child.get_next_sibling()
                self.box.remove(child)
                child = nxt
            self.lines = []
            for r in rows:
                ln = LyricLine(r["text"], self._px, synced)
                if synced:
                    click = Gtk.GestureClick()
                    click.connect("released", lambda *_a, t=r["t"]: self.on_seek(t))
                    ln.add_controller(click)
                self.box.append(ln)
                self.lines.append(ln)
            self.scroll.get_vadjustment().set_value(0)
        self.status.set_label(status if not rows else "")
        self.status.set_visible(not rows)

    def set_pos(self, pos: float) -> None:
        if not self.synced or not self.rows or not self.get_mapped():
            return
        self._pad()
        lo, hi, cur = 0, len(self.rows) - 1, -1
        while lo <= hi:
            mid = (lo + hi) >> 1
            if self.rows[mid]["t"] <= pos:
                cur, lo = mid, mid + 1
            else:
                hi = mid - 1
        if cur != self.current:
            self.current = cur
            for i, ln in enumerate(self.lines):
                if ln.bright:
                    ln.set_state(1 if i < cur else 2 if i == cur else 0, 0.0)
            self._centre()
        if 0 <= cur < len(self.lines):
            # how far through the line: as long as the words would take to sing, at most the gap to the next line
            a = self.rows[cur]["t"]
            b = self.rows[cur + 1]["t"] if cur + 1 < len(self.rows) else a + 6
            text = self.rows[cur]["text"] or "♪"
            dur = min(max(0.3, b - a), max(1.2, len(text) * 0.075))
            if self.lines[cur].bright:
                self.lines[cur].set_state(2, max(0.0, min(1.0, (pos - a) / dur)))

    def _centre(self, jump: bool = False) -> None:
        if self.held or not 0 <= self.current < len(self.lines):
            return
        ok, bounds = self.lines[self.current].compute_bounds(self.box)
        adj = self.scroll.get_vadjustment()
        if not ok or adj.get_page_size() <= 1:
            return
        target = bounds.get_y() + bounds.get_height() / 2 - adj.get_page_size() * 0.4
        target = max(adj.get_lower(), min(target, adj.get_upper() - adj.get_page_size()))
        if self._anim:
            self._anim.skip()
        if jump:
            adj.set_value(target)
            return
        self._anim = Adw.TimedAnimation.new(self.scroll, adj.get_value(), target, 450, Adw.PropertyAnimationTarget.new(adj, "value"))
        self._anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self._anim.play()
