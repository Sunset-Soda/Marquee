"""Looking for a newer Marquee and installing it: the same steps as the Qt version, shared code in core/updater.py."""
from __future__ import annotations

import subprocess
import sys
import threading

from gi.repository import GLib

from .. import __version__
from ..core import updater


def _log(msg: str) -> None:
    print(f"marquee: updater: {msg}", file=sys.stderr, flush=True)


class Updates:
    """state: idle, checking, uptodate, available, downloading, ready, error. `listeners` are called (on the UI thread) on every change."""

    def __init__(self, win):
        self.win, self.lib = win, win.lib
        self.state, self.info, self.message, self.pct = "idle", {}, "", 0.0
        self.path = updater.appimage_path()               # the AppImage being run, when it can replace itself
        self.listeners: list = []
        if self.auto_check:
            GLib.timeout_add_seconds(8, lambda: (self.check(True), False)[1])      # a little after start, so the window opens first

    @property
    def auto_check(self) -> bool:
        return bool(self.lib.prefs.get("update_check", True))

    def set_auto_check(self, on: bool) -> None:
        self.lib.prefs["update_check"] = bool(on)
        self.lib.save()

    def _changed(self) -> None:
        for fn in list(self.listeners):
            fn()

    def check(self, quiet: bool = False) -> None:
        if self.state in ("checking", "downloading"):
            return
        if not quiet:
            self.state, self.message = "checking", ""
            self._changed()

        def work():
            try:
                info = updater.check(__version__)
                GLib.idle_add(self._checked, info, quiet)
            except Exception as e:                        # noqa: BLE001
                GLib.idle_add(self._failed, str(e), quiet)
        threading.Thread(target=work, daemon=True).start()

    def _checked(self, info: dict, quiet: bool) -> None:
        self.info = dict(info)
        if info["newer"]:
            _log(f"{info['latest']} is available (this is {__version__})")
            self.state = "available"
            if quiet and self.lib.prefs.get("update_told") != info["latest"]:
                self.lib.prefs["update_told"] = info["latest"]
                self.lib.save()
                self.win.toast(f"Marquee {info['latest']} is available. Preferences has it.")
        elif not quiet or self.state == "checking":
            self.state = "uptodate"
        self._changed()

    def _failed(self, why: str, quiet: bool) -> None:
        _log(f"could not check: {why}")
        if not quiet:
            self.state, self.message = "error", "Could not reach GitHub to check. Try again in a moment."
            self._changed()

    def install(self) -> None:
        if self.state != "available" or not self.path:
            return
        self.state, self.pct, self.message = "downloading", 0.0, ""
        self._changed()
        info, target = dict(self.info), self.path

        def progress(p: float) -> None:
            GLib.idle_add(self._progress, p)

        def work():
            try:
                updater.install(target, info, progress=progress)
                GLib.idle_add(self._installed)
            except Exception as e:                        # noqa: BLE001
                _log(f"install failed: {e}")
                GLib.idle_add(self._failed, f"The update could not be installed: {e}", False)
        threading.Thread(target=work, daemon=True).start()

    def _progress(self, p: float) -> None:
        self.pct = p
        self._changed()

    def _installed(self) -> None:
        _log(f"installed {self.info.get('latest')}")
        self.state = "ready"
        self._changed()

    def restart(self) -> None:
        """Start the new version and close this one."""
        if self.state != "ready" or not self.path:
            return
        try:
            subprocess.Popen([self.path], start_new_session=True, stdin=subprocess.DEVNULL)
        except OSError as e:
            self.message = f"The new version is installed but could not be started: {e}"
            self._changed()
            return
        self.win.get_application().quit()

    def open_page(self) -> None:
        from gi.repository import Gio
        Gio.AppInfo.launch_default_for_uri(self.info.get("page") or updater.RELEASES, None)

    def status_text(self) -> str:
        s = self.state
        return ("Checking for a newer version…" if s == "checking" else "You have the latest version." if s == "uptodate"
                else f"Version {self.info.get('latest', '')} is available." if s == "available"
                else f"Downloading version {self.info.get('latest', '')}…" if s == "downloading"
                else f"Version {self.info.get('latest', '')} is installed. Restart Marquee to use it." if s == "ready"
                else self.message if s == "error" else "Check whether a newer version has been released.")
