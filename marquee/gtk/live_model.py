"""Live TV's data and work for the GTK page: playlists and the guide (core/iptv.py), the channel you are on, the media keys' channel
up and down. The same as the Live TV part of qt/controller.py, with GLib in place of signals."""
from __future__ import annotations

import sys
import threading
import time as _time
from types import SimpleNamespace

from gi.repository import GLib

from ..core import iptv
from .livestream import open_stream


def _log(msg: str) -> None:
    print(f"marquee: live: {msg}", file=sys.stderr, flush=True)


class LiveModel:
    def __init__(self, win):
        self.win = win
        self.store = iptv.Store()
        self.listeners: list = []
        self.busy = False
        self.status = ""
        self.view = (iptv.ALL, "")                       # what channel up and down steps through
        self._player = None
        self._started = False

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    # ---- loading --------------------------------------------------------------------------------------
    def start(self) -> None:
        """The first time the page is opened: read the guide again when it is old."""
        if not self._started:
            self._started = True
            if self.store.stale():
                self.refresh(False)

    def refresh(self, force: bool) -> None:
        if self.busy or not self.store.playlists:
            return
        self.busy, self.status = True, "Loading…"
        self.changed()

        def work():
            try:
                err = self.store.refresh(force=force, progress=lambda m: GLib.idle_add(self._progress, m))
            except Exception as e:
                err = str(e) or e.__class__.__name__
            GLib.idle_add(self._done, err)
        threading.Thread(target=work, daemon=True).start()

    def _progress(self, msg: str) -> bool:
        self.status = msg
        self.changed()
        return False

    def _done(self, err: str) -> bool:
        self.busy = False
        _log(f"{len(self.store.channels)} channels, guide for {len(self.store.epg_of)}" + (f", {err}" if err else ""))
        self.changed()
        return False

    def status_line(self) -> str:
        if self.busy:
            return self.status or "Loading…"
        st = self.store
        if not st.playlists:
            return ""
        parts = [f"{len(st.channels)} channels"]
        if st.epg_of:
            parts.append(f"guide for {len(st.epg_of)}")
        elif st.channels:
            parts.append("no guide data")
        if st.error:
            parts.append(st.error)
        return " · ".join(parts)

    # ---- playlists --------------------------------------------------------------------------------------
    def playlists(self) -> list[dict]:
        return [{"name": p.name, "url": p.url, "epg": p.epg} for p in self.store.playlists]

    def add_playlist(self, name: str, url: str, epg: str) -> None:
        if url.strip():
            self.store.add_playlist(name.strip() or "My TV", url, epg.strip())
            self.refresh(True)
            self.changed()

    def remove_playlist(self, index: int) -> None:
        self.store.remove_playlist(index)
        self.changed()
        if self.store.playlists:
            self.refresh(True)

    # ---- channels -----------------------------------------------------------------------------------------
    def groups(self) -> list[tuple[str, str, int]]:
        return self.store.groups()

    def row(self, ch, now_t: float, num: int = 0) -> dict:
        cur, nxt = self.store.now_next(ch.id, now_t)
        prog = 0.0
        if cur and cur.end > cur.start:
            prog = max(0.0, min(1.0, (now_t - cur.start) / (cur.end - cur.start)))
        return {"cid": ch.id, "name": ch.name, "logo": ch.logo, "group": ch.group, "num": ch.number or num,
                "fav": self.store.is_favourite(ch.id), "now": cur.title if cur else "", "next": nxt.title if nxt else "",
                "progress": prog, "guide": ch.id in self.store.epg_of}

    def channels(self, group: str, query: str) -> list[dict]:
        """Channels of a group or search with what is on now. Remembers the view for channel up and down."""
        self.view = (group or iptv.ALL, query)
        now_t = _time.time()
        pos = {c.id: i + 1 for i, c in enumerate(self.store.channels)}
        return [self.row(ch, now_t, pos.get(ch.id, 0)) for ch in self.store.select(group, query)[:3000]]

    def channel(self, cid: str) -> dict:
        ch = self.store.by_id.get(cid)
        if not ch:
            return {}
        pos = {c.id: i + 1 for i, c in enumerate(self.store.channels)}
        return self.row(ch, _time.time(), pos.get(cid, 0))

    def programmes(self, cid: str, t0: float, t1: float) -> list:
        return self.store.between(cid, t0, t1)

    def toggle_favourite(self, cid: str) -> None:
        self.store.toggle_favourite(cid)
        self.changed()

    @property
    def last(self) -> str:
        last = str(self.win.lib.prefs.get("live_last", ""))
        return last[5:] if last[5:] in self.store.by_id else ""

    def remember(self, cid: str) -> None:
        if cid and self.win.lib.prefs.get("live_last") != "live:" + cid:
            self.win.lib.prefs["live_last"] = "live:" + cid
            self.win.lib.save()

    @property
    def autoplay(self) -> bool:
        return bool(self.win.lib.prefs.get("live_autoplay", True))

    # ---- playing ----------------------------------------------------------------------------------------------
    def make_item(self, cid: str, media=None):
        """What the player needs for a channel; raises RuntimeError with a plain message when it can't be played."""
        ch = self.store.by_id[cid]
        now, _n = self.store.now_next(cid)
        title, sub = ch.name, now.title if now else (ch.group or "Live")
        if media is not None:                       # the preview's own picture, handed over so the channel doesn't pause
            return SimpleNamespace(id="live:" + cid, video_id="", title=title, sub=sub, path="", uri="", stream=None, media=media,
                                   carry=True, pos=0.0, resumable=False, exists=True, live=True)
        uri = self.win.yt.proxy.passthrough(ch.url)
        return SimpleNamespace(id="live:" + cid, video_id="", title=title, sub=sub, path="", uri=uri, stream=open_stream(uri),
                               media=None, carry=False, pos=0.0, resumable=False, exists=True, live=True)

    def watch(self, cid: str) -> None:
        try:
            item = self.make_item(cid, self.win.live_page.hand_over(cid))
        except RuntimeError as e:
            self.win.toast(str(e))
            return
        self.remember(cid)
        self.win.play_live(item)

    # what the player page calls (the same few as the YouTube and torrent models)
    def register_player(self, key: str, page) -> None:
        self._player = page

    def release_player(self, page) -> None:
        if self._player is page:
            self._player = None
        item = page.item
        if getattr(item, "carry", False) and page.media is not None:
            GLib.idle_add(self._back_to_preview, item.id[5:], page.media)   # out of full screen: the same picture carries on in the preview
            page.media = None                                               # (so the player page doesn't stop it)

    def _back_to_preview(self, cid: str, media) -> bool:
        page = self.win.live_page
        if page.get_mapped() and page.media is None and self.win.player is None:
            page.take_back(cid, media)
        else:
            media.set_playing(False)
            media.clear()
        return False

    def save_position(self, item, pos: float, dur: float) -> None:
        pass

    def step(self, page, delta: int) -> bool:
        cid = getattr(page.item, "id", "")[5:]
        ch = self.store.neighbour(cid, delta, *self.view)
        if not ch:
            return False
        try:
            item = self.make_item(ch.id)
        except RuntimeError as e:
            self.win.toast(str(e))
            return False
        self.remember(ch.id)
        page.load(item)
        return True
