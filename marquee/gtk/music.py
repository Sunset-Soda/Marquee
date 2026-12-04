"""The music player: one song at a time out of a play queue, in the window, so it keeps going while you browse.
The bar at the bottom of the window (MiniPlayer) and the media keys both just control and show this."""
from __future__ import annotations

import sys

from gi.repository import Gio, GLib, Gtk

import threading

from ..core import lyrics as ly, spectrum
from ..core.playqueue import PlayQueue


def _log(msg: str) -> None:
    print(f"marquee: music: {msg}", file=sys.stderr, flush=True)


class MusicEngine:
    def __init__(self, win):
        self.win = win
        self.pq = PlayQueue()
        self.media: Gtk.MediaFile | None = None
        self.current = ""                    # the track id that is playing, or loading
        self.loading = False
        self.error = ""
        self.volume = 1.0
        self.listeners: list = []
        self.lyric_rows: list[dict] = []     # the lyrics of the song that plays: [{t, text}]
        self.lyric_synced = False
        self.lyric_status = ""
        self.lyric_offset = 0.0              # seconds; positive shows the lyrics earlier
        self._lyric_dur = 0.0
        self._refined_for = ""
        self.lyrics_listeners: list = []
        self._analyzer = None
        GLib.timeout_add(500, self._tick)

    # ---- what the bar shows ---------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return bool(self.current)

    @property
    def info(self) -> dict:
        return self.win.ytm.known.get(self.current, {}) if self.current else {}

    @property
    def playing(self) -> bool:
        return bool(self.media and self.media.get_playing())

    def position(self) -> float:
        return self.media.get_timestamp() / 1e6 if self.media and self.media.is_prepared() else 0.0

    def duration(self) -> float:
        d = self.media.get_duration() / 1e6 if self.media and self.media.is_prepared() else 0.0
        return d or float(self.info.get("dur") or 0)

    # ---- lyrics (the same lookup and the same hand-set offsets as the Qt version) ------------------------
    @property
    def lyrics_on(self) -> bool:
        return bool(self.win.lib.prefs.get("lyrics_default", False)) if self._lyrics_on is None else self._lyrics_on

    _lyrics_on: bool | None = None

    def set_lyrics_on(self, on: bool) -> None:
        self._lyrics_on = on
        if on and not self.lyric_rows and self.current:
            self.ask_lyrics()
        self._lyrics_changed()

    def _lyrics_changed(self) -> None:
        for fn in list(self.lyrics_listeners):
            fn()

    def _reset_lyrics(self) -> None:
        self.lyric_rows, self.lyric_synced, self.lyric_status, self._lyric_dur = [], False, "", 0.0
        self.lyric_offset = float((self.win.lib.prefs.get("lyric_offsets") or {}).get(self.current, 0.0))
        if self.lyrics_on and self.current:
            self.ask_lyrics()
        self._lyrics_changed()

    def ask_lyrics(self) -> None:
        tid, i = self.current, self.info
        if not tid:
            return
        self.lyric_status = "Looking for lyrics…"
        api = self.win.ytm.api
        own = (lambda: api.lyrics(i["vid"])) if i.get("vid") else None

        def work():
            got = ly.lookup_track(i.get("artist", ""), i.get("title", ""), i.get("album", ""), float(i.get("dur") or 0), first=own)
            GLib.idle_add(self._lyrics_done, tid, got)
        threading.Thread(target=work, daemon=True).start()
        self._lyrics_changed()

    def _lyrics_done(self, tid: str, got) -> bool:
        if tid != self.current:
            return False
        self._lyric_dur = got.duration if got else 0.0
        self.lyric_rows = got.as_rows() if got else []
        self.lyric_synced = bool(got and got.synced)
        self.lyric_status = "" if self.lyric_rows else "No lyrics found for this song."
        print(f"marquee: music: lyrics for {tid}: " + (f"{len(got.lines)} lines, {'timed' if got.synced else 'plain'}, from {got.source}" if got else "none"),
              file=sys.stderr, flush=True)
        self.auto_offset()
        self._lyrics_changed()
        return False

    def auto_offset(self) -> None:
        """Timings made for a recording of a different length: look for a version that fits, else start from the difference
        (unless you have set an offset by hand for this song)."""
        audio = self.duration()
        tid = self.current
        offsets = self.win.lib.prefs.get("lyric_offsets") or {}
        if not self.lyric_synced or audio <= 0 or tid in offsets:
            return
        d = self._lyric_dur - audio
        o = round(d, 1) if 2.0 <= abs(d) <= 30.0 else 0.0
        if o and self._refined_for != tid:
            self._refined_for = tid
            i = self.info

            def work():
                got = ly.refine(i.get("artist", ""), i.get("title", ""), i.get("album", ""), audio)
                if got:
                    GLib.idle_add(self._lyrics_done, tid, got)
            threading.Thread(target=work, daemon=True).start()
        if o != self.lyric_offset:
            self.lyric_offset = o
            self._lyrics_changed()

    def nudge_lyrics(self, d: float) -> None:
        self.set_offset(round(self.lyric_offset + d, 1))

    def set_offset(self, seconds: float) -> None:
        self.lyric_offset = seconds
        offsets = dict(self.win.lib.prefs.get("lyric_offsets") or {})
        if abs(seconds) < 0.05:
            offsets.pop(self.current, None)
        else:
            offsets[self.current] = round(seconds, 2)
        self.win.lib.prefs["lyric_offsets"] = offsets
        self.win.lib.save()
        self._lyrics_changed()

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()
        i = self.info
        self.win.mpris.update(i.get("title", ""), i.get("artist", ""), i.get("cover", ""), self.playing, self.active)

    def _tick(self) -> bool:
        if self.active:
            for fn in list(self.listeners):
                fn()
        return True

    # ---- playing ---------------------------------------------------------------------------------------
    def start(self, tracks: list[dict], index: int) -> None:
        """Make `tracks` the queue and play the one at `index`."""
        rows = [t for t in tracks if isinstance(t, dict) and t.get("id")]
        if not rows or not 0 <= index < len(rows):
            return
        self.win.ytm._remember(rows)
        ids = [t["id"] for t in rows]
        self.pq.start(ids, ids[index])
        self.play(ids[index])

    def bands(self) -> list[float]:
        """Audio levels at the playing position for the visualiser (resting bars when ffmpeg is missing)."""
        try:
            if self._analyzer:
                return self._analyzer.bands(self.position()) if self.playing else self._analyzer.rest()
        except Exception:
            pass
        return [0.0] * spectrum.BANDS

    def wave(self) -> list[float]:
        """The waveform around the playing position, for the Scope style."""
        try:
            if self._analyzer:
                return self._analyzer.wave(self.position())
        except Exception:
            pass
        return [0.0] * 96

    def _start_analyzer(self, track_id: str, addr: str) -> bool:
        if self.current == track_id and self._analyzer is None:
            try:
                self._analyzer = spectrum.Analyzer(addr).start()           # the levels are read from the stream itself
            except Exception:
                self._analyzer = None
        return False

    def _stop_analyzer(self) -> None:
        if self._analyzer:
            self._analyzer.stop()
            self._analyzer = None

    def _drop_media(self) -> None:
        self._stop_analyzer()
        if self.media is not None:
            self.media.set_playing(False)
            self.media.clear()
            self.media = None

    def play(self, track_id: str) -> None:
        self.win.pod.pause()                             # music and podcast episodes never play together
        self._drop_media()
        self.current, self.loading, self.error = track_id, True, ""
        self.pq.play(track_id)
        self._reset_lyrics()
        self.changed()
        ytm = self.win.ytm
        ytm.resolve(track_id, lambda info: self._ready(track_id, info), lambda msg: self._failed(track_id, msg))

    def _ready(self, track_id: str, info: dict) -> None:
        if self.current != track_id:                     # you picked something else while this was loading
            return
        ytm = self.win.ytm
        addr = ytm.address(info)
        media = self.media = Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(addr))
        if spectrum.available():
            GLib.timeout_add(4000, self._start_analyzer, track_id, addr)   # a few seconds in, so the start of the song isn't competing for the line
        media.set_volume(self.volume)
        media.connect("notify::ended", lambda m, _p: m.get_ended() and self.next(True))
        media.connect("notify::error", lambda m, _p: m.get_error() and self._failed(track_id, m.get_error().message))
        media.connect("notify::playing", lambda *_: self.changed())
        media.connect("notify::prepared", lambda *_: (self.auto_offset(), self.changed()))
        media.set_playing(True)
        self.loading = False
        t = ytm.known.get(track_id)
        if t:
            ytm.store.played(t)
            ytm.changed()
        ytm.prefetch(self.pq.peek())
        self.changed()

    def _failed(self, track_id: str, msg: str) -> None:
        if self.current != track_id:
            return
        _log(f"{track_id}: {msg}")
        self.loading = False
        self.error = f"Couldn’t play “{self.info.get('title') or 'this song'}”. {msg}"
        self.win.toast(self.error[:160])
        self.changed()

    def toggle(self) -> None:
        if self.media:
            self.media.set_playing(not self.media.get_playing())

    def next(self, auto: bool = False) -> None:
        n = self.pq.next(auto)
        if n:
            self.play(n)
        elif auto:
            self.stop()

    def previous(self) -> None:
        if self.position() > 3:
            self.seek(0.0)
            return
        n = self.pq.previous()
        if n:
            self.play(n)
        else:
            self.seek(0.0)

    def seek(self, seconds: float) -> None:
        if self.media and self.media.is_prepared() and self.media.is_seekable():
            self.media.seek(int(max(0.0, seconds) * 1e6))

    def stop(self) -> None:
        self._drop_media()
        self.current, self.loading, self.error = "", False, ""
        self._reset_lyrics()
        self.changed()

    def pause(self) -> None:
        if self.media:
            self.media.set_playing(False)

    def set_volume(self, v: float) -> None:
        self.volume = v
        if self.media:
            self.media.set_volume(v)

    def set_shuffle(self, on: bool) -> None:
        self.pq.set_shuffle(on)
        self.win.ytm.prefetch(self.pq.peek())
        self.changed()

    def cycle_repeat(self) -> str:
        mode = self.pq.cycle_repeat()
        self.changed()
        return mode

    def command(self, cmd: str) -> None:
        """A media key."""
        if cmd == "playpause":
            self.toggle()
        elif cmd == "play" and self.media:
            self.media.set_playing(True)
        elif cmd == "pause":
            self.pause()
        elif cmd == "next":
            self.next()
        elif cmd == "previous":
            self.previous()
        elif cmd == "stop":
            self.stop()
