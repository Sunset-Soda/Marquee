"""The music visualiser: bars, mirror, wave or dots drawn from the song's audio levels (core/spectrum.py), as in the Qt version.
`full` is the wide one behind the cover: it stands on a baseline 72% of the way down, is drawn softer, and is mirrored faintly below."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

STYLES = (("bars", "Bars"), ("mirror", "Mirror"), ("wave", "Wave"), ("dots", "Dots"), ("scope", "Scope"), ("off", "Off"))


class Visualizer(Gtk.Widget):
    __gtype_name__ = "MarqueeVisualizer"

    def __init__(self, full: bool):
        super().__init__()
        self.full = full
        self.bands: list[float] = []
        self.wave: list[float] = []
        self.style = "bars"
        self.color = Gdk.RGBA()
        self.color.parse("#c2a0ff")
        self.set_can_target(False)

    def set_color(self, hexcolor: str) -> None:
        self.color.parse(hexcolor)
        self._dot = None                      # redrawn in the new colour when next needed

    _dot = None

    def _dot_texture(self) -> Gdk.Texture:
        """A soft-edged round dot in the bar colour, drawn once: a texture is far cheaper to draw hundreds of times than a clipped circle."""
        if self._dot is None:
            n, buf = 32, bytearray()
            for y in range(n):
                for x in range(n):
                    d = ((x + 0.5 - n / 2) ** 2 + (y + 0.5 - n / 2) ** 2) ** 0.5
                    a = max(0.0, min(1.0, n / 2 - d))             # one pixel of edge
                    buf += bytes((int(self.color.red * 255 * a), int(self.color.green * 255 * a), int(self.color.blue * 255 * a), int(255 * a)))
            self._dot = Gdk.MemoryTexture.new(n, n, Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED, GLib.Bytes.new(bytes(buf)), n * 4)
        return self._dot

    def update(self, bands: list[float], style: str, wave: list[float] | None = None) -> None:
        self.bands, self.style, self.wave = bands, style, wave or []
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
        elif style == "scope":
            self._scope(snap, w, h, alpha)
        elif style == "dots":
            cols = n if self.full else 32
            rows = 9
            cw, ch = w / cols, h / rows
            r = min(cw, ch) * 0.32
            tex = self._dot_texture()
            lit, unlit = [], []
            for c in range(cols):
                on = max(1, min(rows, round(self._at(c, cols) * rows)))
                for q in range(rows):
                    (lit if q < on else unlit).append(self._rect(c * cw + cw / 2 - r, h - (q * ch + ch / 2) - r, 2 * r, 2 * r))
            for rects, a in ((unlit, alpha * 0.2), (lit, alpha)):      # two passes, so each is one opacity layer
                snap.push_opacity(a)
                for rc in rects:
                    snap.append_texture(tex, rc)
                snap.pop()

    def _scope(self, snap: Gtk.Snapshot, w: float, h: float, alpha: float) -> None:
        """The waveform as one thick line through the middle: each step is a thin bar joining one sample to the next."""
        wv = self.wave or [0.0]
        cnt = len(wv)
        step = w / max(1, cnt - 1)
        thick = 3.0
        for i in range(cnt - 1):
            y1, y2 = h / 2 + wv[i] * h * 0.45, h / 2 + wv[i + 1] * h * 0.45
            top = min(y1, y2) - thick / 2
            self._fill(snap, i * step, top, step + 1.0, abs(y2 - y1) + thick, thick / 2, alpha)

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
