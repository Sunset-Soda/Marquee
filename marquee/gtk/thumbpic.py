"""A picture of a fixed size, cropped to fill it. (A Gtk.Picture asks for the size of the image it holds, however small a size it is
told to want, so a thumbnail grows to whatever the download was.)"""
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Graphene, Gtk


class ThumbPic(Gtk.Widget):
    def __init__(self, w: int, h: int):
        super().__init__(overflow=Gtk.Overflow.HIDDEN, halign=Gtk.Align.START, valign=Gtk.Align.START)
        self.w, self.h = w, h
        self.tex = None

    def do_measure(self, orientation, for_size):
        n = self.w if orientation == Gtk.Orientation.HORIZONTAL else self.h
        return n, n, -1, -1

    def set_paintable(self, tex) -> None:
        self.tex = tex
        self.queue_draw()

    def do_snapshot(self, snap) -> None:
        tex = self.tex
        w, h = self.get_width(), self.get_height()
        if tex is None or w <= 0 or h <= 0:
            return
        iw, ih = tex.get_width(), tex.get_height()
        if iw <= 0 or ih <= 0:
            return
        k = max(w / iw, h / ih)                       # as large as it takes to fill both ways, the rest cropped
        sw, sh = iw * k, ih * k
        snap.save()
        snap.translate(Graphene.Point().init((w - sw) / 2, (h - sh) / 2))
        tex.snapshot(snap, sw, sh)
        snap.restore()
