"""The window's podcast player. Like the music player it lives here, not on a page, so an episode keeps playing while you look at
something else; the Podcasts page shows and controls it. Where you stopped is written every few seconds."""
from __future__ import annotations

import re
import subprocess
import sys
import threading

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from ..core.streamproxy import ffmpeg_path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _log(msg: str) -> None:
    print(f"marquee: podcasts: {msg}", file=sys.stderr, flush=True)


class PodEngine:
    """An episode is read by ffmpeg and handed to the player as one plain audio stream (the same way live streams are), starting
    wherever you ask: GTK's own file player crashes inside GStreamer on some podcast files, and this also gives every episode the
    same seeking. Each seek or skip simply starts the stream again from the new place."""

    def __init__(self, win):
        self.win = win
        self.media: Gtk.MediaFile | None = None
        self.key = ""
        self.info: dict = {}
        self.error = ""
        self.volume = 1.0
        self.listeners: list = []
        self._proc: subprocess.Popen | None = None
        self._base = 0.0                                    # where in the episode the stream now playing began
        self._probed = 0.0                                  # the length ffmpeg reported
        self._stderr: list[str] = []
        self._ticks = 0
        self._starts = 0
        GLib.timeout_add(500, self._tick)

    @property
    def model(self):
        return self.win.pods

    @property
    def active(self) -> bool:
        return bool(self.key)

    @property
    def playing(self) -> bool:
        return bool(self.media and self.media.get_playing())

    @property
    def speed(self) -> float:
        return float(self.model.store.speed or 1.0)

    def set_speed(self, rate: float) -> None:
        """Faster or slower: ffmpeg changes the pitch-preserving tempo, so the stream is started again from where it is."""
        if abs(rate - self.speed) < 0.01:
            return
        at = self.position() if self.media is not None else 0.0
        self.model.store.set_speed(rate)
        if self.key and self.media is not None:
            self._open(at, playing=self.playing)
        self.changed()

    def position(self) -> float:
        # the stream's own clock runs at the chosen speed, so a second of it covers `speed` seconds of the episode
        return self._base + (self.media.get_timestamp() / 1e6 if self.media is not None else 0.0) * self.speed

    def duration(self) -> float:
        return float(self.info.get("dur") or 0) or self._probed

    def changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    def _tick(self) -> bool:
        if self.active:
            self._ticks += 1
            if self._ticks % 10 == 0 and self.playing:      # every five seconds
                self.save()
            self.changed()
        return True

    # ---- playing ---------------------------------------------------------------------------------------
    def play(self, key: str) -> None:
        i = self.model.episode_info(key)
        if not i.get("url"):
            return
        if key == self.key and self.media is not None:
            if not self.playing:
                self.media.set_playing(True)
            return
        self.save()
        self._drop()
        self.win.music.stop()                               # one sound at a time
        self.key, self.info, self.error, self._probed = key, i, "", 0.0
        _log(f"playing {i['title'][:60]!r} from {i['pos']:.0f}s")
        self._open(i["pos"] if i["pos"] > 5 else 0.0)

    def _open(self, at: float, playing: bool = True) -> None:
        """Start the stream from `at` seconds in."""
        self._drop_stream()
        exe = ffmpeg_path()
        if not exe:
            self.error = "Podcasts need ffmpeg, which isn’t installed."
            self.changed()
            return
        cmd = [exe, "-hide_banner", "-nostdin", "-loglevel", "info", "-user_agent", UA,
               "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
        if at > 0:
            cmd += ["-ss", f"{at:.2f}"]
        cmd += ["-i", self.info["url"], "-vn", "-map", "0:a:0"]
        if abs(self.speed - 1.0) > 0.01:
            cmd += ["-af", f"atempo={self.speed:.3f}"]
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-flush_packets", "1", "-f", "mpegts", "pipe:1"]
        try:
            proc = self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        except OSError as e:
            self.error = f"This episode could not be played. {e}"
            self.changed()
            return
        self._base = at
        self._stderr = []
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        media = self.media = Gtk.MediaFile.new_for_input_stream(Gio.UnixInputStream.new(proc.stdout.fileno(), False))
        media.set_volume(self.volume)
        media.connect("notify::ended", self._ended)
        media.connect("notify::error", self._failed)
        media.connect("notify::playing", lambda *_: self.changed())
        media.set_playing(playing)
        self.changed()

    def _read_stderr(self, proc) -> None:
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            m = re.match(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", line)
            if m:
                self._probed = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            elif re.search(r"error|failed|invalid|not found|403|404|denied|unsupported", line, re.I):
                self._stderr.append(line)
                _log(f"ffmpeg: {line}")

    def _ended(self, media, _p) -> None:
        if media is not self.media or not media.get_ended() or not self.key:
            return
        d = self.duration()
        if d > 0 and self.position() < d - 45:
            # the stream stopped well before the end: the file could not be read (or the connection dropped); say so
            msg = (self._stderr[-1] if self._stderr else "The download stopped early.")
            _log(f"{self.key}: stopped at {self.position():.0f}s of {d:.0f}s ({msg})")
            self.error = f"This episode stopped early. {msg}"
        else:
            self.model.mark_played(self.key, True)
        self.changed()

    def _failed(self, media, _p) -> None:
        err = media.get_error()
        if media is self.media and err is not None:
            _log(f"{self.key}: {err.message}")
            self.error = f"This episode could not be played. {err.message}"
            self.changed()

    def _drop_stream(self) -> None:
        m, self.media = self.media, None
        if m is not None:
            m.set_playing(False)
            m.clear()
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass
            threading.Thread(target=p.wait, daemon=True).start()

    _drop = _drop_stream

    def toggle(self) -> None:
        if not self.media:
            return
        if self.media.get_ended():
            self._open(0.0)
        else:
            self.media.set_playing(not self.media.get_playing())

    def pause(self) -> None:
        if self.media and self.media.get_playing():
            self.media.set_playing(False)
            self.save()

    def skip(self, seconds: float) -> None:
        d = self.duration()
        self.seek(max(0.0, min(d - 1 if d > 1 else 1e9, self.position() + seconds)))

    def seek(self, seconds: float) -> None:
        if self.key and self.media is not None:
            self._open(max(0.0, seconds), playing=self.playing)

    def save(self) -> None:
        if self.key and self.media is not None and self.duration() > 0:
            self.model.save_position(self.key, self.position(), self.duration())

    def stop(self) -> None:
        self.save()
        self._drop_stream()
        self.key, self.info, self.error = "", {}, ""
        self.changed()

    def set_volume(self, v: float) -> None:
        self.volume = v
        if self.media:
            self.media.set_volume(v)
