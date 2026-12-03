"""The music visualiser: bars, mirror, wave or dots drawn from the song's audio levels (core/spectrum.py), as in the Qt version.
`full` is the wide one behind the cover: it stands on a baseline 72% of the way down, is drawn softer, and is mirrored faintly below."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, Graphene, Gsk, Gtk

STYLES = (("bars", "Bars"), ("mirror", "Mirror"), ("wave", "Wave"), ("dots", "Dots"), ("off", "Off"))


class Visualizer(Gtk.Widget):
    __gtype_name__ = "MarqueeVisualizer"

    def __init__(self, full: bool):
        super().__init__()
        self.full = full
        self.bands: list[float] = []
        self.style = "bars"
        self.color = Gdk.RGBA()
        self.color.parse("#c2a0ff")
        self.set_can_target(False)

    def set_color(self, hexcolor: str) -> None:
        self.color.parse(hexcolor)

    def update(self, bands: list[float], style: str) -> None:
        self.bands, self.style = bands, style
        self.queue_draw()

    # ---- drawing ---------------------------------------------------------------------------------------
    def _rect(self, x: float, y: float, w: float, h: float) -> Graphene.Rect:
        return Graphene.Rect().init(x, y, max(w, 0.0), max(h, 0.0))

    def _fill(self, snap: Gtk.Snapshot, x: float, y: float, w: float, h: float, radius: float, alpha: float) -> None:
        c = Gdk.RGBA()
        c.red, c.green, c.blue, c.alpha = self.color.red, self.color.green, self.color.blue, alpha
        r = self._rect(x, y, w, h)
        if radius > 0.5:
            rr = Gsk.RoundedRect()
            rr.init_from_rect(r, min(radius, w / 2, h / 2))
            snap.push_rounded_clip(rr)
            snap.append_color(c, r)
            snap.pop()
        else:
            snap.append_color(c, r)

    def _at(self, i: int, count: int) -> float:
        v = self.bands
        return v[min(len(v) - 1, i * len(v) // count)] if v else 0.0

    def _draw(self, snap: Gtk.Snapshot, w: float, h: float, alpha: float) -> None:
        """One picture standing on y = h."""
        style = self.style
        n = max(24, round(w / 40)) if self.full else 48
        if style in ("bars", "mirror"):
            gap = 15 if self.full else 4
            bw = (w - gap * (n - 1)) / n
            for i in range(n):
                bh = max(4.0, self._at(i, n) * h)
                y = h - bh if style == "bars" else (h - bh) / 2
                self._fill(snap, i * (bw + gap), y, bw, bh, min(bw / 2, 4), alpha)
        elif style == "wave":
            m = n if self.full else 80
            bw = w / m
            for i in range(m):
                bh = max(3.0, self._at(i, m) * h * 0.95)
                self._fill(snap, i * bw, h - bh, bw + 0.5, bh, 0, alpha * 0.6)
        elif style == "dots":
            cols = n if self.full else 32
            rows = 9
            cw, ch = w / cols, h / rows
            r = min(cw, ch) * 0.32
            for c in range(cols):
                lit = max(1, min(rows, round(self._at(c, cols) * rows)))
                for q in range(rows):
                    self._fill(snap, c * cw + cw / 2 - r, h - (q * ch + ch / 2) - r, 2 * r, 2 * r, r, alpha * (1.0 if q < lit else 0.2))

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        w, H = float(self.get_width()), float(self.get_height())
        if w < 2 or H < 2 or self.style == "off":
            return
        if not self.full:
            self._draw(snap, w, H, 1.0)
            return
        base = H * 0.72
        snap.push_clip(self._rect(0, 0, w, base))
        self._draw(snap, w, base, 0.5)
        snap.pop()
        snap.push_clip(self._rect(0, base, w, H - base))          # the reflection: the same picture upside down, below the baseline
        snap.save()
        snap.translate(Graphene.Point().init(0, base * 2))
        snap.scale(1, -1)
        self._draw(snap, w, base, 0.14)
        snap.restore()
        snap.pop()
