"""GTK 4 + libadwaita entry point: `python3 -m marquee --toolkit gtk`."""
from __future__ import annotations

import sys

from ..core.desktop import Desktop


def run(files: list[str], gtk_args: list[str], dt: Desktop) -> int:
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib
    except (ImportError, ValueError) as e:
        print(f"marquee: the GTK frontend needs PyGObject with GTK 4 and libadwaita: {e}", file=sys.stderr)
        return 1
    from ..core.library import Library
    from .window import MainWindow

    class App(Adw.Application):
        def __init__(self):
            super().__init__(application_id="io.github.marquee.Marquee", flags=Gio.ApplicationFlags.HANDLES_OPEN)
            self.lib = Library().load()
            self.win = None
            GLib.set_application_name("Marquee")

        def do_activate(self):
            if self.win is None:
                self.win = MainWindow(self, self.lib)
            self.win.present()

        def do_open(self, gfiles, n_files, hint):
            self.do_activate()
            self.win.add_paths([f.get_path() for f in gfiles if f.get_path()])

    app = App()
    if files:                                       # files named on the command line are added to the library
        app.lib.add_paths(files)
    return app.run([sys.argv[0], *gtk_args])
