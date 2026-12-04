"""A video player built on GStreamer directly, with the same few calls the player page makes on a Gtk.MediaFile (so the page works with either),
plus what GtkMediaFile cannot do: choose an audio track and change the speed.

It needs GStreamer's GTK 4 plugin (Arch: gst-plugin-gtk4, Fedora: gstreamer1-plugin-gtk4, Debian/Ubuntu: gstreamer1.0-gtk4).
When that is missing, `available()` says so and the player page keeps using Gtk.MediaFile, without the track and speed menus."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import gi
from gi.repository import GLib, GObject

_Gst = None
_checked = False
_ok = False


def _log(msg: str) -> None:
    print(f"marquee: gstreamer: {msg}", file=sys.stderr, flush=True)


def available() -> bool:
    """GStreamer, its playbin, and the GTK 4 video sink are all there."""
    global _Gst, _checked, _ok
    if _checked:
        return _ok
    _checked = True
    try:
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        _Gst = Gst
        _ok = bool(Gst.ElementFactory.find("playbin") and Gst.ElementFactory.find("gtk4paintablesink"))
        if not _ok:
            _log("the GTK 4 video sink (gtk4paintablesink) isn't installed; using GTK's own player (no audio-track or speed menus)")
    except (ValueError, ImportError) as e:
        _log(f"not available ({e}); using GTK's own player")
        _ok = False
    return _ok


class GstMedia(GObject.Object):
    playing = GObject.Property(type=bool, default=False)
    ended = GObject.Property(type=bool, default=False)
    prepared = GObject.Property(type=bool, default=False)
    error = GObject.Property(type=object)

    def __init__(self, uri: str, keep=None):
        super().__init__()
        Gst = _Gst
        self.keep = keep                                  # something that must stay alive while this plays (a pipe's stream)
        self.rate = 1.0
        self._pos = 0
        self._dur = 0
        self._want_playing = False
        self.pipeline = Gst.ElementFactory.make("playbin", None)
        self.sink = Gst.ElementFactory.make("gtk4paintablesink", None)
        self.paintable = self.sink.props.paintable
        self.pipeline.set_property("video-sink", self.sink)
        self.pipeline.set_property("uri", uri)
        try:                                              # Marquee draws subtitles itself: no second set from inside the file
            flags = int(self.pipeline.get_property("flags"))
            self.pipeline.set_property("flags", flags & ~0x4)
        except Exception as e:
            _log(f"could not turn off built-in subtitles: {e}")
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        self._bus = bus
        self._bus_id = bus.connect("message", self._message)
        self.pipeline.set_state(Gst.State.PAUSED)         # preroll: `prepared` turns true when it is ready
        self.tracks: list[dict] = []

    # ---- ways in -----------------------------------------------------------------------------------------
    @classmethod
    def for_uri(cls, uri: str) -> "GstMedia":
        return cls(uri)

    @classmethod
    def for_path(cls, path: str) -> "GstMedia":
        return cls(GLib.filename_to_uri(path, None))

    @classmethod
    def for_stream(cls, stream) -> "GstMedia":
        """A Gio.UnixInputStream (a pipe): read through its file descriptor."""
        return cls(f"fd://{stream.get_fd()}", keep=stream)

    # ---- what the page asks of it ---------------------------------------------------------------------------
    def set_playing(self, on: bool) -> None:
        Gst = _Gst
        self._want_playing = bool(on)
        if self.pipeline is None:
            return
        if on and self.ended:
            self.set_property("ended", False)
        self.pipeline.set_state(Gst.State.PLAYING if on else Gst.State.PAUSED)

    def get_playing(self) -> bool:
        return bool(self.playing)

    def get_ended(self) -> bool:
        return bool(self.ended)

    def is_prepared(self) -> bool:
        return bool(self.prepared)

    def get_error(self):
        return self.error

    def get_timestamp(self) -> int:
        """Where it is, in microseconds."""
        if self.pipeline is None:
            return self._pos
        ok, pos = self.pipeline.query_position(_Gst.Format.TIME)
        if ok:
            self._pos = pos // 1000
        return self._pos

    def get_duration(self) -> int:
        if self.pipeline is None:
            return self._dur
        ok, dur = self.pipeline.query_duration(_Gst.Format.TIME)
        if ok and dur > 0:
            self._dur = dur // 1000
        return self._dur

    def seek(self, micro: int) -> None:
        self._seek(max(0, int(micro)), self.rate)

    def _seek(self, micro: int, rate: float) -> None:
        Gst = _Gst
        if self.pipeline is None:
            return
        if self.ended:
            self.set_property("ended", False)
        self._pos = micro
        flags = Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE
        self.pipeline.seek(rate, Gst.Format.TIME, flags, Gst.SeekType.SET, micro * 1000, Gst.SeekType.NONE, 0)

    def set_volume(self, v: float) -> None:
        if self.pipeline is None:
            return
        self.pipeline.set_property("volume", max(0.0, float(v)))

    def set_muted(self, m: bool) -> None:
        if self.pipeline is None:
            return
        self.pipeline.set_property("mute", bool(m))

    def clear(self) -> None:
        if self.pipeline is None:
            return
        try:
            self._bus.disconnect(self._bus_id)
            self._bus.remove_signal_watch()
        except Exception:
            pass
        self.pipeline.set_state(_Gst.State.NULL)
        self.pipeline = None
        self.keep = None
        self.paintable = None

    # ---- speed and audio tracks ----------------------------------------------------------------------------
    def set_rate(self, rate: float) -> None:
        """Play faster or slower (the pitch is kept) from where it is now."""
        rate = max(0.25, min(4.0, float(rate)))
        if self.pipeline is None or abs(rate - self.rate) < 0.01:
            return
        self.rate = rate
        self._seek(self.get_timestamp(), rate)

    def audio_tracks(self) -> list[dict]:
        """[{index, label}] for the sound tracks in the file (one or none means there is nothing to choose)."""
        return list(self.tracks)

    def current_audio(self) -> int:
        if self.pipeline is None:
            return 0
        try:
            return int(self.pipeline.get_property("current-audio"))
        except Exception:
            return 0

    def set_audio(self, index: int) -> None:
        if self.pipeline is None:
            return
        try:
            self.pipeline.set_property("current-audio", int(index))
        except Exception as e:
            _log(f"could not switch the audio track: {e}")

    def _find_tracks(self) -> None:
        if self.pipeline is None:
            return
        n = 0
        try:
            n = int(self.pipeline.get_property("n-audio"))
        except Exception:
            pass
        out = []
        for i in range(n):
            lang = title = ""
            try:
                tags = self.pipeline.emit("get-audio-tags", i)
                if tags is not None:
                    ok, v = tags.get_string("language-code")
                    lang = v if ok else ""
                    if not lang:
                        ok, v = tags.get_string("language-name")
                        lang = v if ok else ""
                    ok, v = tags.get_string("title")
                    title = v if ok else ""
            except Exception:
                pass
            out.append({"index": i, "label": _label(i, lang, title)})
        self.tracks = out

    # ---- GStreamer talking back --------------------------------------------------------------------------------
    def _message(self, _bus, msg) -> None:
        Gst = _Gst
        t = msg.type
        if self.pipeline is None:
            return
        if t == Gst.MessageType.ASYNC_DONE:
            if not self.prepared:
                self._find_tracks()
                self.set_property("prepared", True)
        elif t == Gst.MessageType.STATE_CHANGED and msg.src == self.pipeline:
            _old, new, _pending = msg.parse_state_changed()
            self.set_property("playing", new == Gst.State.PLAYING)
        elif t == Gst.MessageType.EOS:
            self.set_property("playing", False)
            self.set_property("ended", True)
        elif t == Gst.MessageType.ERROR:
            err, debug = msg.parse_error()
            _log(f"error: {err.message} ({debug})")
            self.set_property("error", SimpleNamespace(message=err.message))
        elif t == Gst.MessageType.STREAM_START and self.prepared:
            self._find_tracks()


_NAMES = {"en": "English", "eng": "English", "es": "Spanish", "spa": "Spanish", "fr": "French", "fra": "French", "fre": "French",
          "de": "German", "deu": "German", "ger": "German", "it": "Italian", "ita": "Italian", "pt": "Portuguese", "por": "Portuguese",
          "ja": "Japanese", "jpn": "Japanese", "ko": "Korean", "kor": "Korean", "zh": "Chinese", "zho": "Chinese", "chi": "Chinese",
          "ru": "Russian", "rus": "Russian", "nl": "Dutch", "nld": "Dutch", "dut": "Dutch", "sv": "Swedish", "swe": "Swedish",
          "pl": "Polish", "pol": "Polish", "tr": "Turkish", "tur": "Turkish", "ar": "Arabic", "ara": "Arabic", "hi": "Hindi", "hin": "Hindi",
          "und": ""}


def _label(i: int, lang: str, title: str) -> str:
    name = _NAMES.get(lang.lower(), lang) if lang else ""
    if title and name and name.lower() not in title.lower():
        return f"{title} ({name})"
    return title or name or f"Track {i + 1}"
