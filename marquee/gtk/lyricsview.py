"""Lyrics that follow the song. With timings the line being sung is bright, the ones before it fade and the list scrolls to keep it
in view; without timings it is plain text you scroll yourself. Click a line to jump to it."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

_css_done = False


def _css() -> None:
    global _css_done
    if _css_done:
        return
    _css_done = True
    from gi.repository import Gdk
    prov = Gtk.CssProvider()
    prov.load_from_string("""
        label.np-line { font-size: 32px; font-weight: 800; color: rgba(255,255,255,0.9); }
        label.np-line.timed { color: rgba(255,255,255,0.35); }
        label.np-line.timed.sung { color: rgba(255,255,255,0.6); }
        label.np-line.timed.now { color: rgba(255,255,255,0.35); }
        label.np-status { color: rgba(255,255,255,0.7); }
    """)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class LyricsView(Gtk.Overlay):
    def __init__(self, on_seek):
        super().__init__()
        _css()
        self.on_seek = on_seek
        self.rows: list[dict] = []
        self.synced = False
        self.current = -1
        self.labels: list[Gtk.Label] = []
        self.held = False
        self._hold_id = 0
        self._anim = None
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=24, margin_end=24, margin_top=160, margin_bottom=260)
        self.scroll = Gtk.ScrolledWindow(child=self.box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, hexpand=True)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect("scroll", self._hand_scroll)
        self.scroll.add_controller(wheel)
        self.set_child(self.scroll)
        self.status = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, max_width_chars=30)
        self.status.add_css_class("np-status")
        self.add_overlay(self.status)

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

    def set_lyrics(self, rows: list[dict], synced: bool, status: str) -> None:
        if rows != self.rows or synced != self.synced:
            self.rows, self.synced, self.current = rows, synced, -1
            child = self.box.get_first_child()
            while child:
                nxt = child.get_next_sibling()
                self.box.remove(child)
                child = nxt
            self.labels = []
            for r in rows:
                lab = Gtk.Label(label=r["text"] or "♪", xalign=0, wrap=True)
                lab.add_css_class("np-line")
                if synced:
                    lab.add_css_class("timed")
                    click = Gtk.GestureClick()
                    click.connect("released", lambda *_a, t=r["t"]: self.on_seek(t))
                    lab.add_controller(click)
                self.box.append(lab)
                self.labels.append(lab)
            self.scroll.get_vadjustment().set_value(0)
        self.status.set_label(status if not rows else "")
        self.status.set_visible(not rows)

    def set_pos(self, pos: float) -> None:
        if not self.synced or not self.rows:
            return
        lo, hi, cur = 0, len(self.rows) - 1, -1
        while lo <= hi:
            mid = (lo + hi) >> 1
            if self.rows[mid]["t"] <= pos:
                cur, lo = mid, mid + 1
            else:
                hi = mid - 1
        if cur != self.current:
            if 0 <= self.current < len(self.labels):
                self.labels[self.current].set_attributes(None)
            self.current, self._swept = cur, -1
            for i, lab in enumerate(self.labels):
                (lab.add_css_class if i < cur else lab.remove_css_class)("sung")
                (lab.add_css_class if i == cur else lab.remove_css_class)("now")
            self._centre()
        self._sweep(pos)

    _swept = -1

    def _sweep(self, pos: float) -> None:
        """The line being sung fills with white from left to right as it is sung: as long as the words would take to sing, at most the gap."""
        if not 0 <= self.current < len(self.rows):
            return
        a = self.rows[self.current]["t"]
        b = self.rows[self.current + 1]["t"] if self.current + 1 < len(self.rows) else a + 6
        text = self.rows[self.current]["text"] or "♪"
        dur = min(max(0.3, b - a), max(1.2, len(text) * 0.075))
        n = int(max(0.0, min(1.0, (pos - a) / dur)) * len(text))
        if n == self._swept:
            return
        self._swept = n
        attrs = Pango.AttrList()
        if n > 0:
            end = len(text[:n].encode())
            at = Pango.attr_foreground_new(65535, 65535, 65535)
            at.start_index, at.end_index = 0, end
            attrs.insert(at)
        self.labels[self.current].set_attributes(attrs)

    def _centre(self) -> None:
        if self.held or not 0 <= self.current < len(self.labels):
            return
        lab = self.labels[self.current]
        ok, bounds = lab.compute_bounds(self.box)
        if not ok:
            return
        adj = self.scroll.get_vadjustment()
        target = bounds.get_y() + bounds.get_height() / 2 - adj.get_page_size() * 0.4
        target = max(adj.get_lower(), min(target, adj.get_upper() - adj.get_page_size()))
        self._anim = Adw.TimedAnimation.new(self.scroll, adj.get_value(), target, 450, Adw.PropertyAnimationTarget.new(adj, "value"))
        self._anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self._anim.play()
