"""Pictures from the web (video thumbnails, channel avatars): fetched once in the background, kept in the cache folder."""
from __future__ import annotations

import hashlib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gi.repository import GLib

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
        except Exception:                                  # a missing picture just stays blank
            return
        GLib.idle_add(done, str(p))
    _pool.submit(work)
