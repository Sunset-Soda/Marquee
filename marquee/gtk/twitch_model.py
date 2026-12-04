"""The Twitch page's work off the UI thread: signing in, who you follow and who is live, and opening a channel (or the saved copy
of its broadcast). The same recipe as qt/twitch_ctl.py, with listeners instead of signals. See core/twitch.py."""
from __future__ import annotations

import sys
import threading
import time

from gi.repository import GLib

from ..core import twitch as tw
from ..core.youtube import cookie_spec

LIVE_EVERY = 20                         # seconds: the least time between two reads of who is live
FOLLOWING_EVERY = 15 * 60               # the follow list itself changes rarely


def _log(msg: str) -> None:
    print(f"marquee: twitch: {msg}", file=sys.stderr, flush=True)


class TwitchModel:
    def __init__(self, win):
        self.win = win
        self.store = tw.Store()
        self.api = tw.Twitch(self.store)
        self.live: list[dict] = []
        self.following: list[dict] = []
        self.busy = False
        self.error = ""
        self.login: dict | None = None            # the sign-in in progress: {user_code, url, ...}
        self.stream: dict = {}
        self.channel = ""
        self.vod: dict | None = None              # the saved copy Twitch is building of this stream, when there is one
        self.listeners: list = []                 # fn() when anything on the page's face changes
        self.events: list = []                    # fn(name, *args): "stream", "failed", "vod", "vodfailed"
        self._loaded_at = 0.0
        self._following_at = 0.0
        self._login_stop = threading.Event()
        self._token = 0
        self._ads = None
        self._rec = None
        self._pending_rec = None
        self._vod_src: dict | None = None

    # ---- plumbing ----------------------------------------------------------------------------------------
    @property
    def dlp(self):
        return self.win.yt.dlp

    @property
    def proxy(self):
        return self.win.yt.proxy

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    def _event(self, name: str, *args) -> None:
        for fn in list(self.events):
            fn(name, *args)

    def _ui(self, fn, *args) -> None:
        GLib.idle_add(lambda: (fn(*args), False)[1])

    # ---- what the page shows -----------------------------------------------------------------------------
    @property
    def signed_in(self) -> bool:
        return self.store.signed_in

    @property
    def offline(self) -> list[dict]:
        on = {s["login"] for s in self.live}
        return [c for c in self.following if c["login"] not in on]

    @property
    def has_browser(self) -> bool:
        return bool(getattr(self.dlp, "browser", ""))

    def set_client_id(self, text: str) -> None:
        text = text.strip()
        if text != self.store.client_id:
            self.store.client_id = text
            if self.store.signed_in:
                self.store.sign_out()                   # a login belongs to one application
            self.store.save()
            self.error = ""
            self.changed()

    def set_option(self, name: str, value) -> None:
        setattr(self.store, name, value)
        self.store.save()
        self.changed()

    def set_quality(self, quality: str) -> None:
        self.set_option("quality", quality if quality.isdigit() else "best")

    # ---- signing in --------------------------------------------------------------------------------------
    def sign_in(self) -> None:
        if self.login is not None:
            return
        self.error = ""

        def start():
            try:
                login = self.api.start_login()
            except tw.TwitchError as e:
                self._ui(self._login_state, "failed", str(e))
                return
            self.login = login
            self._ui(self.changed)
            self._login_stop.clear()
            while not self._login_stop.is_set() and time.time() < login["expires"]:
                self._login_stop.wait(login["interval"])
                if self._login_stop.is_set():
                    return
                try:
                    if self.api.poll_login(login):
                        self._ui(self._login_state, "done", "")
                        return
                except tw.TwitchError as e:
                    self._ui(self._login_state, "failed", str(e))
                    return
            self._ui(self._login_state, "failed", "The code ran out before it was used. Press Sign in to get a new one.")
        threading.Thread(target=start, daemon=True).start()

    def cancel_sign_in(self) -> None:
        self._login_stop.set()
        self.login = None
        self.changed()

    def _login_state(self, kind: str, message: str) -> None:
        self.login = None
        if kind == "done":
            self.error = ""
            self._following_at = self._loaded_at = 0.0
            self.changed()
            self.refresh()
        else:
            self.error = message
            self.changed()

    def sign_out(self) -> None:
        self.store.sign_out()
        self.live, self.following = [], []
        self.changed()

    # ---- who is live -------------------------------------------------------------------------------------
    def refresh(self, force: bool = False) -> None:
        """Read who is live (and, now and then, the whole follow list). Called when the page opens and every little while."""
        if not self.store.signed_in or self.busy:
            return
        now = time.time()
        if not force and now - self._loaded_at < LIVE_EVERY:
            return
        self.busy = True
        self.changed()
        need_following = now - self._following_at > FOLLOWING_EVERY or not self.following

        def work():
            try:
                live = self.api.live()
                following = self.api.following() if need_following else None
            except tw.TwitchError as e:
                self._ui(self._load_failed, str(e))
                return
            except Exception as e:
                _log(f"refresh: {e!r}")
                self._ui(self._load_failed, "Couldn’t read your channels from Twitch.")
                return
            self._ui(self._loaded, live, following)
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, live, following) -> None:
        self.busy = False
        self.error = ""
        self.live = live
        self._loaded_at = time.time()
        if following is not None:
            self.following = following
            self._following_at = self._loaded_at
        self.changed()

    def _load_failed(self, message: str) -> None:
        self.busy = False
        self.error = message
        self.changed()

    # ---- playing -----------------------------------------------------------------------------------------
    def ad_pending(self) -> bool:
        """A commercial break is listed ahead of the channel."""
        return bool(self._ads and self._ads.pending())

    def advance(self) -> None:
        """The commercial break has played: the channel carries on from where it ended."""
        if self._ads:
            self._ads.advance()

    def play(self, text: str) -> None:
        """Open a channel: a name from your list, or a name or twitch.tv link you typed."""
        login = tw.channel_login(text)
        if not login:
            self.error = "That isn’t a Twitch channel name or link."
            self.changed()
            return
        self._token += 1
        token = self._token
        self.channel, self.stream, self.error = login, {}, ""
        self.vod = self._vod_src = None
        self.changed()
        dlp = self.dlp
        spec = cookie_spec(dlp.browser) if getattr(dlp, "browser", "") else ""

        def work():
            try:
                info = tw.resolve(dlp.exe, login, self.store, spec)
            except tw.TwitchError as e:
                self._ui(self._play_failed, token, login, str(e))
                return
            except Exception as e:
                _log(f"{login}: {e!r}")
                self._ui(self._play_failed, token, login, "Couldn’t open that channel.")
                return
            try:                                            # breaks and the channel are separate videos: play each as its own playlist
                text = tw.fetch_playlist(info["url"])
                state = tw.AdState()
                px = self.proxy
                rec = self._record(info["url"], px)
                if rec:
                    state.rec = rec
                    text = rec.text()
                    starts_in_ad = state.open(text, rec.base)
                    if not starts_in_ad:                                # begin close to live, not at the oldest piece held
                        starts_in_ad = state.seek(text, max(state.floor, rec.status()["live"] - 6.0))
                else:
                    starts_in_ad = state.open(text, info["url"])
                self._ads = state
                self._pending_rec = rec
                # GTK's player reads one plain byte stream, so each part goes through ffmpeg without the chunked framing Qt's gets
                info = dict(info, raw=info["url"], startsInAd=starts_in_ad,
                            adUrl=px.passthrough(px.add_hls(info["url"], "ad", state)),
                            url=px.passthrough(px.add_hls(info["url"], "main", state)))
                if starts_in_ad:
                    _log(f"{login}: the stream opens with a commercial break; playing it, then the channel")
            except Exception as e:
                _log(f"{login}: playlist read failed: {e!r}")
                self._ui(self._play_failed, token, login, str(e) if "ffmpeg" in str(e) else "Couldn’t read that channel’s stream.")
                return
            self._ui(self._played, token, login, info)
        threading.Thread(target=work, daemon=True).start()

    def _record(self, url: str, px):
        """Start keeping the channel on disk (for pause / rewind / Live); None when that is off or not possible."""
        import os
        if os.environ.get("MARQUEE_DVR") == "0":
            return None
        try:
            mins = float(os.environ.get("MARQUEE_DVR_MINUTES", "30"))
        except ValueError:
            mins = 30.0
        self._drop_rec()
        rec = tw.Recorder(url, window=mins * 60)
        px.add_rec(rec)
        rec.start()
        if not rec.wait(12):
            _log("recording not available for this stream; playing without pause/rewind")
            rec.stop()
            return None
        self._rec = rec
        _log(f"recording the last {mins:.0f} minutes (pause / rewind / Live)")
        return rec

    def _drop_rec(self) -> None:
        rec, self._rec = self._rec, None
        if rec:
            rec.stop()

    def dvr_status(self) -> dict:
        rec = self._rec
        if not rec or rec.stopped:
            return {"alive": False}
        rec.touch()                                         # the page asks every second while it is open: that keeps the recording going through a long pause
        st = rec.status()
        a = self._ads.ad if self._ads and self._ads.ad else None
        return dict(st, floor=self._ads.floor if self._ads else 0.0, adStart=a[0] if a else 0.0, adEnd=a[1] if a else 0.0, ended=rec.ended)

    def seek_back(self, back: float) -> bool:
        """Move to `back` seconds behind live (0 = live). True when that spot is inside a commercial break (play the break first)."""
        rec = self._rec
        if not rec or not self._ads:
            return False
        st = rec.status()
        target = st["live"] - (back if back > 0 else 6.0)
        target = max(target, st["oldest"])
        in_ad = self._ads.seek(rec.text(), target)
        _log(f"seek: {back:.0f}s back -> {st['live'] - target:.0f}s behind live (kept {st['live'] - st['oldest']:.0f}s)"
             + ("; that is inside a commercial break, playing it first" if in_ad else ""))
        return in_ad

    def stop_recording(self) -> None:
        self._drop_rec()

    def _played(self, token: int, login: str, info) -> None:
        if token != self._token:
            rec = self._pending_rec
            if rec and rec is not self._rec:
                rec.stop()
            return                                          # you opened something else meanwhile
        _log(f"{login}: {info['height']}p" + (", ad-free route" if info["adfree"] else "") + (f" ({info['note']})" if info["note"] else ""))
        self.stream = dict(info, login=login)
        self.changed()
        self._event("stream", login)
        self.probe("when it opened")
        self._look_for_vod(token, login)

    def _look_for_vod(self, token: int, login: str) -> None:
        if not self.store.signed_in:
            return

        def work():
            found = None
            try:
                found = tw.current_vod(self.api._api, login)
                _log("saved copy of this broadcast: " + (f"found ({found['id']})" if found else "none (the channel does not save broadcasts, or keeps them private)"))
            except Exception as e:
                _log(f"saved copy of this broadcast: could not look ({e})")
            self._ui(self._vod_found, token, found)
        threading.Thread(target=work, daemon=True).start()

    def _vod_found(self, token: int, found) -> None:
        if token != self._token:
            return
        self.vod = found
        self.changed()

    def vod_open(self, offset: float) -> None:
        """Play the saved copy of this broadcast from `offset` seconds in (0 = from the very beginning). Answers with the "vod" / "vodfailed" events."""
        vod, token = self.vod, self._token
        if not vod:
            self._event("vodfailed", "This channel has no saved copy of the broadcast to go back into.")
            return
        dlp = self.dlp
        spec = cookie_spec(dlp.browser) if getattr(dlp, "browser", "") else ""

        def work():
            import urllib.request
            try:
                src = self._vod_src
                if not src:
                    src = self._vod_src = tw.resolve_vod(dlp.exe, vod["id"], self.store, spec)
                px = self.proxy
                local = px.add_vod(src["url"], src["headers"])
                with urllib.request.urlopen(urllib.request.Request(src["url"], headers={"User-Agent": tw.UA}), timeout=15) as r:
                    text = r.read(8_000_000).decode("utf-8", "replace")
                _, total = tw.cut_vod(text, src["url"], offset)
                url = px.passthrough(f"{local}?from={max(0.0, offset):.1f}")
                _log(f"playing the saved broadcast from {offset:.0f}s (it is {total:.0f}s long so far)")
                if token == self._token:
                    self._ui(self._event, "vod", url, max(0.0, min(offset, total)), total)
            except tw.TwitchError as e:
                self._vod_src = None
                self._ui(self._event, "vodfailed", str(e))
            except Exception as e:
                self._vod_src = None
                _log(f"saved broadcast failed: {e!r}")
                self._ui(self._event, "vodfailed", "Couldn’t open the saved copy of this broadcast.")
        threading.Thread(target=work, daemon=True).start()

    def _play_failed(self, token: int, login: str, message: str) -> None:
        if token != self._token:
            return
        _log(f"{login}: {message}")
        self.error = message
        self.changed()
        self._event("failed", login, message)

    def probe(self, why: str) -> None:
        """Print what the current stream's playlist holds (for finding out why a stream stalls or stays black)."""
        url = self.stream.get("raw") or ""
        if not url:
            return

        def work():
            _log(f"playlist check ({why}):")
            for line in tw.playlist_summary(url):
                _log("  " + line)
        threading.Thread(target=work, daemon=True).start()

    def stop(self) -> None:
        self._token += 1
        self.vod = self._vod_src = None
        self._drop_rec()
        self.channel, self.stream = "", {}
        self.changed()

    def quit(self) -> None:
        self._login_stop.set()
        self._drop_rec()
