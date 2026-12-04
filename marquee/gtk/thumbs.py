"""Pictures from the web (video thumbnails, channel avatars): fetched once in the background, kept in the cache folder."""
from __future__ import annotations

import hashlib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import sys

from gi.repository import Gdk, GLib

_pool = ThreadPoolExecutor(max_workers=6)
_dir = Path(GLib.get_user_cache_dir()) / "marquee" / "gtk-thumbs"
_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"


def _path(url: str) -> Path:
    return _dir / (hashlib.sha1(url.encode()).hexdigest() + ".img")


def get(url: str, done) -> None:
    """Call done(path) on the UI thread when the picture at url is on disk (at once if it already is). Failures are silent."""
    if not url or not url.startswith("http"):
        return
    p = _path(url)
    if p.exists() and p.stat().st_size > 0:
        done(str(p))
        return

    def work():
        try:
            _dir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = r.read(4_000_000)
            tmp = p.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(p)
        except Exception as e:                             # a missing picture just stays blank
            print(f"marquee: thumbnail {url[:70]}: {e}", file=sys.stderr, flush=True)
            return
        GLib.idle_add(done, str(p))
    _pool.submit(work)


def fill(pic, url: str) -> None:
    """Put the picture at url into a Gtk.Picture (or Gtk.Image) once it is on disk. Read as bytes and sniffed by content, which
    works whatever the cached file is called and whatever the type (a Gtk.Picture.set_filename needs a type it can guess)."""
    def show(path: str) -> None:
        try:
            with open(path, "rb") as f:
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(f.read()))
        except (GLib.Error, OSError) as e:
            print(f"marquee: thumbnail {path}: can't be read: {e}", file=sys.stderr, flush=True)
            return
        if hasattr(pic, "set_paintable"):
            pic.set_paintable(tex)
        else:
            pic.set_from_paintable(tex)
    get(url, show)
