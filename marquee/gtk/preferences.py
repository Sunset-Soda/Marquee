"""Preferences. Every setting is kept in the same files as the Qt version uses (preferences, youtube.json, subtitle login), so the two
versions share them. Settings for a page (YouTube, Music, Live TV) take effect when that page runs."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from .. import __version__
from ..core import opensubs, sponsorblock
from ..core import youtube as yt

SCHEMES = (("system", "Follow the system", Adw.ColorScheme.DEFAULT), ("light", "Light", Adw.ColorScheme.FORCE_LIGHT),
           ("dark", "Dark", Adw.ColorScheme.FORCE_DARK))
VIZ = (("bars", "Bars"), ("mirror", "Mirror"), ("wave", "Wave"), ("dots", "Dots"), ("scope", "Scope"), ("off", "Off"))
QUALITY = (("auto", "Auto (by connection)"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"), ("360", "360p (starts fastest)"))
CACHE = (("1", "Keep 1 video"), ("3", "Keep 3 videos"), ("10", "Keep 10 videos"), ("exit", "Delete when Marquee closes"))
BROWSER_NAMES = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "librewolf": "LibreWolf"}


def apply_scheme(lib) -> None:
    """Set light, dark or the system's choice from what was saved."""
    want = lib.prefs.get("color_scheme", "system")
    scheme = next((s for k, _, s in SCHEMES if k == want), Adw.ColorScheme.DEFAULT)
    Adw.StyleManager.get_default().set_color_scheme(scheme)


def _combo(title: str, options, current: str, on_change, subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, subtitle=subtitle)
    row.set_model(Gtk.StringList.new([label for _, label in options]))
    row.set_selected(next((n for n, (k, _) in enumerate(options) if k == current), 0))
    row.connect("notify::selected", lambda r, _p: on_change(options[r.get_selected()][0]))
    return row


def _switch(title: str, active: bool, on_change, subtitle: str = "") -> Adw.SwitchRow:
    row = Adw.SwitchRow(title=title, subtitle=subtitle, active=active)
    row.connect("notify::active", lambda r, _p: on_change(r.get_active()))
    return row


def _note(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, wrap=True, xalign=0, margin_bottom=6)
    label.add_css_class("dim-label")
    label.add_css_class("caption")
    return label


def open_preferences(win, lib, section: str = "") -> None:
    dlg = Adw.PreferencesWindow(transient_for=win, modal=True, title="Preferences", search_enabled=True)
    dlg.add(_general(win, lib))
    dlg.add(_youtube(lib))
    subs = _subtitles(lib)
    dlg.add(subs)
    if section == "subtitles":
        dlg.set_visible_page(subs)
    dlg.present()


# ---- General ----------------------------------------------------------------------------------------------
def _general(win, lib) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")

    look = Adw.PreferencesGroup(title="Appearance")

    def scheme(key: str) -> None:
        lib.prefs["color_scheme"] = key
        lib.save()
        apply_scheme(lib)
    look.add(_combo("Colour scheme", [(k, label) for k, label, _ in SCHEMES], lib.prefs.get("color_scheme", "system"), scheme,
                    "Light, dark, or whatever the system is set to"))
    page.add(look)

    up = win.updates
    group = Adw.PreferencesGroup(title="Updates", description=f"Marquee {__version__}")
    status = Adw.ActionRow(title="Status")
    status.set_subtitle_lines(0)
    progress = Gtk.ProgressBar(valign=Gtk.Align.CENTER, width_request=120)
    buttons = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
    status.add_suffix(progress)
    status.add_suffix(buttons)
    notes = Gtk.Label(wrap=True, xalign=0, selectable=True, margin_top=6)
    notes.add_css_class("caption")

    def refresh() -> None:
        status.set_subtitle(GLib.markup_escape_text(up.status_text()))
        progress.set_visible(up.state == "downloading")
        progress.set_fraction(up.pct)
        while (child := buttons.get_first_child()) is not None:
            buttons.remove(child)

        def add(label: str, fn, suggested: bool = False, sensitive: bool = True) -> None:
            b = Gtk.Button(label=label, sensitive=sensitive)
            if suggested:
                b.add_css_class("suggested-action")
            b.connect("clicked", lambda *_: fn())
            buttons.append(b)
        if up.state == "available":
            add("Update Now", up.install, True) if up.path else add("Open Release Page", up.open_page, True)
        elif up.state == "ready":
            add("Restart Now", up.restart, True)
        elif up.state != "downloading":
            add("Check for Updates", up.check, sensitive=up.state != "checking")
        notes.set_visible(up.state == "available" and bool(up.info.get("notes")))
        notes.set_text(up.info.get("notes", ""))
    up.listeners.append(refresh)
    dlg_cleanup = lambda *_: up.listeners.remove(refresh) if refresh in up.listeners else None      # noqa: E731
    group.connect("destroy", dlg_cleanup)
    refresh()
    group.add(status)
    group.add(notes)
    if up.state == "available" and not up.path:
        group.add(_note("This copy of Marquee is not an AppImage, so it can't replace itself. Open the release page to get the new "
                        "version, or update it the way you installed it."))
    group.add(_switch("Check for updates when Marquee starts", up.auto_check, up.set_auto_check))
    page.add(group)

    music = Adw.PreferencesGroup(title="Music")
    music.add(_combo("Visualiser", VIZ, str(lib.prefs.get("viz", "bars")), lambda k: _pref(lib, "viz", k)))
    music.add(_switch("Show lyrics when a song starts", bool(lib.prefs.get("lyrics_default", False)),
                      lambda on: _pref(lib, "lyrics_default", on)))
    page.add(music)

    live = Adw.PreferencesGroup(title="Live TV")
    live.add(_switch("Start playing the last channel when Live TV opens", bool(lib.prefs.get("live_autoplay", True)),
                     lambda on: _pref(lib, "live_autoplay", on)))
    page.add(live)

    subs = Adw.PreferencesGroup(title="Subtitles")
    subs.add(_switch("Line downloaded subtitles up with the speech", bool(lib.prefs.get("sub_autosync", True)),
                     lambda on: _pref(lib, "sub_autosync", on)))
    page.add(subs)
    return page


def _pref(lib, key: str, value) -> None:
    lib.prefs[key] = value
    lib.save()


# ---- YouTube and SponsorBlock ------------------------------------------------------------------------------
def _youtube(lib) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage(title="YouTube", icon_name="media-playback-start-symbolic")
    store = yt.Store()

    group = Adw.PreferencesGroup(title="YouTube", description="Optional. Pick the browser where you are signed in to YouTube and Marquee "
                                 "reads its login to fetch your Recommended videos, the way youtube.com does. That gives Marquee access "
                                 "to your YouTube session, and YouTube may not like automated use of an account, so leave it off if you "
                                 "would rather not risk it. Everything else works without an account.")
    browsers = [("", "Off (no account)")] + [(b, BROWSER_NAMES.get(b, b.capitalize())) for b in yt.BROWSERS]
    group.add(_combo("Recommended tab", browsers, store.browser, store.set_browser))
    group.add(_combo("Default quality", QUALITY, store.quality, store.set_quality))

    cache = _combo("Saved videos", CACHE, store.cache, store.set_cache)
    size = Gtk.Label(valign=Gtk.Align.CENTER)
    size.add_css_class("dim-label")

    def size_text() -> str:
        b = yt.cache_size()
        return "Using empty" if b < 1_000_000 else (f"Using {b / 1e9:.1f} GB" if b >= 1e9 else f"Using {b / 1e6:.0f} MB")
    size.set_text(size_text())
    clear = Gtk.Button(label="Clear Now", valign=Gtk.Align.CENTER)

    def cleared(*_) -> None:
        yt.clear_cache()
        size.set_text(size_text())
    clear.connect("clicked", cleared)
    cache.add_suffix(size)
    cache.add_suffix(clear)
    group.add(cache)
    group.add(_switch("Start quickly at 360p, then switch to the chosen quality", store.fast, store.set_fast))
    page.add(group)

    sb = Adw.PreferencesGroup(title="SponsorBlock", description="Parts are marked by the SponsorBlock community. Only a short code made "
                              "from the video's ID is sent to look them up.")
    chosen = lib.prefs.get("sponsor_categories")
    on_now = [c for c in chosen if c in sponsorblock.CATEGORIES] if isinstance(chosen, list) else list(sponsorblock.DEFAULT)
    rows: list[Adw.SwitchRow] = []

    def master(on: bool) -> None:
        _pref(lib, "sponsorblock", on)
        for r in rows:
            r.set_sensitive(on)
    sb.add(_switch("Skip marked parts of YouTube videos", bool(lib.prefs.get("sponsorblock", True)), master))

    def category(key: str, picked: bool) -> None:
        cur = lib.prefs.get("sponsor_categories")
        cur = [c for c in cur if c in sponsorblock.CATEGORIES] if isinstance(cur, list) else list(sponsorblock.DEFAULT)
        cur = [c for c in cur if c != key] + ([key] if picked else [])
        lib.prefs["sponsor_categories"] = [k for k in sponsorblock.CATEGORIES if k in cur]       # keep a steady order
        lib.save()
    for key, label in sponsorblock.CATEGORIES.items():
        r = _switch(label, key in on_now, lambda on, k=key: category(k, on))
        r.set_sensitive(bool(lib.prefs.get("sponsorblock", True)))
        rows.append(r)
        sb.add(r)
    page.add(sb)
    return page


# ---- Subtitles ---------------------------------------------------------------------------------------------
def _subtitles(lib) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage(title="Subtitles", icon_name="media-view-subtitles-symbolic")
    c = opensubs.load_credentials()
    group = Adw.PreferencesGroup(title="Downloading subtitles", description="Marquee downloads subtitles from OpenSubtitles.com: make a "
                                 "free account there, then create an API key under Profile › API consumers. If OpenSubtitles has nothing, "
                                 "or its daily limit is reached, it can try Subdl as a backup: make a free account at subdl.com and paste "
                                 "its API key below. Keys are saved only on this computer.")
    key = Adw.EntryRow(title="OpenSubtitles API key", text=c.api_key)
    user = Adw.EntryRow(title="OpenSubtitles username", text=c.username)
    password = Adw.PasswordEntryRow(title="OpenSubtitles password", text=c.password)
    subdl = Adw.EntryRow(title="Subdl API key (backup, optional)", text=c.subdl_key)
    lang = Adw.EntryRow(title="Language code (such as en)", text=c.language)
    auto = _switch("Download automatically when a video has none", c.auto, lambda on: save())

    def save(*_) -> None:
        opensubs.save_credentials(opensubs.Credentials(key.get_text(), user.get_text(), password.get_text(), lang.get_text(),
                                                       auto.get_active(), subdl.get_text()))
    for row in (key, user, password, subdl, lang):
        row.set_show_apply_button(True)
        row.connect("apply", save)
        group.add(row)
    group.add(auto)
    page.add(group)
    return page
