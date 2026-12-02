"""Preferences: the settings the GTK version has so far. More arrive with the pages they belong to."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

SCHEMES = (("system", "Follow the system", Adw.ColorScheme.DEFAULT), ("light", "Light", Adw.ColorScheme.FORCE_LIGHT),
           ("dark", "Dark", Adw.ColorScheme.FORCE_DARK))


def apply_scheme(lib) -> None:
    """Set light, dark or the system's choice from what was saved."""
    want = lib.prefs.get("color_scheme", "system")
    scheme = next((s for k, _, s in SCHEMES if k == want), Adw.ColorScheme.DEFAULT)
    Adw.StyleManager.get_default().set_color_scheme(scheme)


def open_preferences(win, lib) -> None:
    dlg = Adw.PreferencesWindow(transient_for=win, modal=True, title="Preferences")
    page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
    group = Adw.PreferencesGroup(title="Appearance")
    row = Adw.ComboRow(title="Colour scheme", subtitle="Light, dark, or whatever the system is set to")
    row.set_model(Gtk.StringList.new([label for _, label, _ in SCHEMES]))
    row.set_selected(next((n for n, (k, _, _) in enumerate(SCHEMES) if k == lib.prefs.get("color_scheme", "system")), 0))

    def changed(r, _p):
        lib.prefs["color_scheme"] = SCHEMES[r.get_selected()][0]
        lib.save()
        apply_scheme(lib)
    row.connect("notify::selected", changed)
    group.add(row)
    page.add(group)
    dlg.add(page)
    dlg.present()
