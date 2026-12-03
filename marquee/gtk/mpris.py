"""Media keys and the desktop's media controls (MPRIS, org.mpris.MediaPlayer2), the same job as qt/mpris.py but through GIO.

GNOME, KDE and most desktops send the keyboard's play/pause/next/previous keys to whatever player is on the session bus under
org.mpris.MediaPlayer2.* and show it in their media widget. Everything here is best effort: with no session bus the app just has no media keys."""
from __future__ import annotations

import sys

from gi.repository import Gio, GLib

NAME = "org.mpris.MediaPlayer2.marquee"
PATH = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"

XML = f"""<node>
 <interface name="{ROOT}">
  <method name="Raise"/><method name="Quit"/>
  <property name="CanQuit" type="b" access="read"/><property name="CanRaise" type="b" access="read"/>
  <property name="HasTrackList" type="b" access="read"/><property name="Identity" type="s" access="read"/>
  <property name="DesktopEntry" type="s" access="read"/>
  <property name="SupportedUriSchemes" type="as" access="read"/><property name="SupportedMimeTypes" type="as" access="read"/>
 </interface>
 <interface name="{PLAYER}">
  <method name="Next"/><method name="Previous"/><method name="Pause"/><method name="PlayPause"/><method name="Stop"/><method name="Play"/>
  <property name="PlaybackStatus" type="s" access="read"/><property name="Metadata" type="a{{sv}}" access="read"/>
  <property name="Rate" type="d" access="read"/><property name="MinimumRate" type="d" access="read"/><property name="MaximumRate" type="d" access="read"/>
  <property name="Volume" type="d" access="read"/>
  <property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/>
  <property name="CanPlay" type="b" access="read"/><property name="CanPause" type="b" access="read"/>
  <property name="CanSeek" type="b" access="read"/><property name="CanControl" type="b" access="read"/>
 </interface>
</node>"""

_COMMANDS = {"Next": "next", "Previous": "previous", "Pause": "pause", "PlayPause": "playpause", "Stop": "stop", "Play": "play"}


class Mpris:
    def __init__(self, on_command):
        """on_command(name) is called on the UI thread with play, pause, playpause, next, previous or stop."""
        self.on_command = on_command
        self.conn = None
        self.status = "Stopped"
        self.meta = {"title": "", "artist": "", "art": ""}
        try:
            self.nodes = Gio.DBusNodeInfo.new_for_xml(XML).interfaces
            Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, self._acquired, None,
                             lambda *_: print("marquee: media keys: could not claim", NAME, file=sys.stderr))
        except Exception as e:                                   # never let this stop the app
            print("marquee: media keys unavailable:", e, file=sys.stderr)

    def _acquired(self, conn, name) -> None:
        try:
            for info in self.nodes:
                conn.register_object(PATH, info, self._call, self._get, None)
            self.conn = conn
            print("marquee: media keys: registered as " + NAME, file=sys.stderr)
        except Exception as e:
            print("marquee: media keys unavailable:", e, file=sys.stderr)

    def _call(self, conn, sender, path, iface, method, params, invocation) -> None:
        cmd = _COMMANDS.get(method) if iface == PLAYER else None
        invocation.return_value(None)
        if cmd:
            GLib.idle_add(self.on_command, cmd)

    def metadata(self) -> GLib.Variant:
        m = {"mpris:trackid": GLib.Variant("o", PATH + "/track/0")}
        if self.meta["title"]:
            m["xesam:title"] = GLib.Variant("s", self.meta["title"])
        if self.meta["artist"]:
            m["xesam:artist"] = GLib.Variant("as", [self.meta["artist"]])
        if self.meta["art"]:
            m["mpris:artUrl"] = GLib.Variant("s", self.meta["art"])
        return GLib.Variant("a{sv}", m)

    def _get(self, conn, sender, path, iface, prop):
        if iface == ROOT:
            return {"CanQuit": GLib.Variant("b", False), "CanRaise": GLib.Variant("b", False), "HasTrackList": GLib.Variant("b", False),
                    "Identity": GLib.Variant("s", "Marquee"), "DesktopEntry": GLib.Variant("s", "io.github.marquee.Marquee"),
                    "SupportedUriSchemes": GLib.Variant("as", []), "SupportedMimeTypes": GLib.Variant("as", [])}.get(prop)
        if prop == "PlaybackStatus":
            return GLib.Variant("s", self.status)
        if prop == "Metadata":
            return self.metadata()
        if prop in ("Rate", "MinimumRate", "MaximumRate", "Volume"):
            return GLib.Variant("d", 1.0)
        if prop == "CanSeek":
            return GLib.Variant("b", False)
        return GLib.Variant("b", True)                           # CanGoNext, CanGoPrevious, CanPlay, CanPause, CanControl

    def update(self, title: str, artist: str, art: str, playing: bool, active: bool) -> None:
        """Tell the desktop what is playing."""
        if self.conn is None:
            return
        status = ("Playing" if playing else "Paused") if active else "Stopped"
        meta = {"title": title, "artist": artist, "art": art}
        changed = {}
        if status != self.status:
            self.status = status
            changed["PlaybackStatus"] = GLib.Variant("s", status)
        if meta != self.meta:
            self.meta = meta
            changed["Metadata"] = self.metadata()
        if not changed:
            return
        try:
            self.conn.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  GLib.Variant("(sa{sv}as)", (PLAYER, changed, ["Rate"])))      # "Rate" as invalidated: harmless, and keeps the array a string array
        except Exception as e:
            print("marquee: media keys:", e, file=sys.stderr)
