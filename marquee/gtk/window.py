"""The main window: a sidebar of sections on the left, the section's page on the right."""
from __future__ import annotations

import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ..core.library import KINDS, Library
from .library_page import LibraryPage
from .mpris import Mpris
from .player_page import PlayerPage
from .live_model import LiveModel
from .live_page import LivePage
from .torrent_model import TorrentModel
from .torrent_page import TorrentPage
from .youtube_model import YoutubeModel
from .youtube_page import YoutubePage
from .shorts_model import ShortsModel
from .shorts_page import ShortsPage
from .pod_engine import PodEngine
from .pod_model import PodcastsModel
from .podcasts_page import PodcastsPage
from .twitch_model import TwitchModel
from .twitch_page import TwitchPage
from .music import MusicEngine
from .miniplayer import MiniPlayer
from .ytmusic_model import YtmModel
from .ytmusic_page import YtMusicPage
from .preferences import apply_scheme, open_preferences
from .updates import Updates

ICONS = Path(__file__).parent / "icons"
# Sections that are not part of the local library, as (id, title, icon file or theme icon). Each gets its page in a later round.
ONLINE = (("live", "Live TV", "live"), ("youtube", "YouTube", "stream"), ("ytmusic", "YouTube Music", "ytmusic"),
          ("shorts", "Shorts", "shorts"), ("twitch", "Twitch", "twitch"), ("torrents", "Torrents", "torrent"))
KIND_ICON = {"movie": "movie", "music": "music", "podcast": "podcasts"}      # the same drawings the Qt version uses


_DRAWN: list[tuple[Gtk.Image, str]] = []        # every icon of ours on screen, to redraw when the theme goes light or dark


def _ink() -> str:
    return "#eeeeec" if Adw.StyleManager.get_default().get_dark() else "#2e3436"


def _icon_file(name: str) -> str:
    """Our drawing of this icon in the colour text has now, written to the cache (GTK would fill an outline drawing solid)."""
    ink = _ink()
    out = Path(GLib.get_user_cache_dir()) / "marquee" / "gtk-icons" / f"{name}-{ink.lstrip('#')}.svg"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text((ICONS / f"{name}.svg").read_text(encoding="utf-8").replace("#000", ink), encoding="utf-8")
    return str(out)


def _recolour(*_) -> None:
    for img, name in _DRAWN:
        img.set_from_file(_icon_file(name))


def icon_widget(name: str, size: int = 16) -> Gtk.Image:
    """One of our own drawings, else a theme icon by that name."""
    if (ICONS / f"{name}.svg").exists():
        if not _DRAWN:
            Adw.StyleManager.get_default().connect("notify::dark", _recolour)
        img = Gtk.Image.new_from_file(_icon_file(name))
        img.set_pixel_size(size)
        _DRAWN.append((img, name))
        return img
    img = Gtk.Image.new_from_icon_name(name)
    img.set_pixel_size(size)
    return img


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app, lib: Library):
        super().__init__(application=app, title="Marquee", default_width=1180, default_height=780)
        self.lib = lib
        apply_scheme(lib)
        self.updates = Updates(self)
        self.yt = YoutubeModel(self)
        self.player = None                                    # the player page that is on screen, which the media keys answer
        self.mpris = Mpris(self.media_command)
        self.ytm = YtmModel(self)
        self.shorts = ShortsModel(self)
        self.twitch = TwitchModel(self)
        self.pods = PodcastsModel(self)
        self.pod = PodEngine(self)                            # the episode that is playing, whatever page you are on
        self.music = MusicEngine(self)                        # the song that is playing, whatever page you are on
        self.torrents = TorrentModel(self)
        self.live = LiveModel(self)
        self.connect("close-request", lambda *_: (self.yt.quit(), self.torrents.quit(), self.twitch_page.shutdown(), self.twitch.quit(), self.pod.stop(), False)[5])
        self._actions()
        self.sections: dict[str, Gtk.Widget] = {}

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()                      # section page at the bottom, the player pushed on top of it
        self.toasts.set_child(self.nav)

        self.split = Adw.NavigationSplitView()
        self.split.set_sidebar(self._build_sidebar())
        self.content = Adw.NavigationPage(title="Marquee")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.content.set_child(self.stack)
        self.split.set_content(self.content)
        root = Adw.NavigationPage(title="Marquee")
        frame = Adw.ToolbarView()
        frame.set_content(self.split)
        frame.add_bottom_bar(MiniPlayer(self))               # shows while music plays
        root.set_child(frame)
        self.nav.connect("pushed", self._pushed)
        self.nav.add(root)
        self.set_content(self.toasts)

        self.library_page = LibraryPage(self)
        self.stack.add_named(self.library_page, "library")
        self.youtube_page = YoutubePage(self)
        self.stack.add_named(self.youtube_page, "youtube")
        self.stack.add_named(TorrentPage(self), "torrents")
        self.live_page = LivePage(self)
        self.stack.add_named(self.live_page, "live")
        from .nowplaying import NowPlayingPage
        self.now_page = NowPlayingPage(self)
        self.stack.add_named(self.now_page, "nowplaying")
        self.shorts_page = ShortsPage(self)
        self.stack.add_named(self.shorts_page, "shorts")
        self.ytm_page = YtMusicPage(self)
        self.stack.add_named(self.ytm_page, "ytmusic")
        self.twitch_page = TwitchPage(self)
        self.stack.add_named(self.twitch_page, "twitch")
        self.pod_page = PodcastsPage(self)
        self.stack.add_named(self.pod_page, "podcasts")
        for sid, title, icon in ONLINE:
            if sid not in ("youtube", "torrents", "live", "ytmusic", "shorts", "twitch"):
                self.stack.add_named(self._soon(title, icon), sid)

        # Look for artwork that is missing, as the app opens (items already tried are skipped). Quietly: no toast.
        missing = [i for i in lib.items if not i.cover and not i.cover_tried]
        if missing:
            self.work(lambda: self.enrich(missing, quiet=True))

        coll, tab = lib.start_view()
        self.library_page.show_collection(coll, tab)
        self.select_section(coll)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)        # drop files or folders on the window to add them
        drop.connect("drop", lambda t, files, x, y: self.add_paths([f.get_path() for f in files.get_files() if f.get_path()]) or True)
        self.add_controller(drop)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

    def _actions(self) -> None:
        prefs = Gio.SimpleAction.new("preferences", None)
        prefs.connect("activate", lambda *_: open_preferences(self, self.lib))
        self.add_action(prefs)
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._about)
        self.add_action(about)

    def _about(self, *_) -> None:
        from .. import APP_NAME, __version__
        dlg = Adw.AboutWindow(transient_for=self, application_name=APP_NAME, version=__version__, developer_name="Marquee",
                              comments="A media library and player.")
        dlg.present()

    # ---- sidebar -------------------------------------------------------------------------
    def _build_sidebar(self) -> Adw.NavigationPage:
        self.rows: dict[str, Gtk.ListBoxRow] = {}
        self.count_labels: dict[str, Gtk.Label] = {}
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        lst.add_css_class("navigation-sidebar")
        lst.connect("row-selected", self._row_selected)
        lst.connect("row-activated", self._row_activated)
        self._heading(lst, "Media")
        for k in KINDS:
            n = self.lib.count(k.id) if k.id != "podcast" else 0
            self._add_row(lst, k.id, k.name, KIND_ICON.get(k.id) or k.gtk_icon, str(n) if n else "", counted=k.id != "podcast")
        self._heading(lst, "Livestreaming")
        for sid, title, icon in ONLINE:
            self._add_row(lst, sid, title, icon)
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Preferences", "win.preferences")
        menu.append("About Marquee", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Main menu", menu_model=menu, primary=True))
        view.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(child=lst, vexpand=True)
        view.set_content(scroll)
        page = Adw.NavigationPage(title="Marquee", child=view)
        GLib.timeout_add_seconds(3, self.refresh_counts)
        self.sidebar_list = lst
        return page

    def _heading(self, lst: Gtk.ListBox, text: str) -> None:
        row = Gtk.ListBoxRow(selectable=False, activatable=False)
        label = Gtk.Label(label=text, xalign=0, margin_top=12, margin_bottom=4, margin_start=12)
        label.add_css_class("dim-label")
        label.add_css_class("heading")
        row.set_child(label)
        lst.append(row)

    def refresh_counts(self) -> bool:
        """The numbers beside Movies, Shows and so on follow the library as things are added, removed or finished scanning."""
        for sid, label in self.count_labels.items():
            n = self.lib.count(sid)
            text = str(n) if n else ""
            if label.get_label() != text:
                label.set_label(text)
            label.set_visible(bool(text))
        return True

    def _add_row(self, lst: Gtk.ListBox, sid: str, title: str, icon: str, count: str = "", counted: bool = False) -> None:
        row = Gtk.ListBoxRow()
        row.section_id = sid
        box = Gtk.Box(spacing=12, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
        box.append(icon_widget(icon))
        box.append(Gtk.Label(label=title, xalign=0, hexpand=True))
        if count or counted:
            n = Gtk.Label(label=count, visible=bool(count))
            n.add_css_class("dim-label")
            n.add_css_class("caption")
            box.append(n)
            if counted:
                self.count_labels[sid] = n
        row.set_child(box)
        lst.append(row)
        self.rows[sid] = row

    def select_section(self, sid: str) -> None:
        row = self.rows.get(sid)
        if row:
            self.sidebar_list.select_row(row)

    def _row_selected(self, lst, row) -> None:
        if row is None:
            return
        sid = row.section_id
        if sid == "podcast":                                     # the feeds page; the files on this computer are one button away
            self.stack.set_visible_child_name("podcasts")
            self.pod_page.opened()
        elif sid in {k.id for k in KINDS}:
            self.library_page.show_collection(sid)
            self.stack.set_visible_child_name("library")
        else:
            self.stack.set_visible_child_name(sid)
            if sid == "youtube":
                self.youtube_page.opened()
            elif sid == "live":
                self.live_page.opened()
            elif sid == "ytmusic":
                self.ytm_page.opened()
            elif sid == "shorts":
                self.shorts_page.opened()
            elif sid == "twitch":
                self.twitch_page.opened()
            if sid != "shorts":
                self.shorts_page.stop()
            if sid != "live":
                self.live_page.stop_preview()
        if self.split.get_collapsed():
            self.split.set_show_content(True)

    def _row_activated(self, lst, row) -> None:
        """Pressing Podcasts again, from the files on this computer, comes back to the feeds."""
        if row.section_id == "podcast" and self.stack.get_visible_child_name() != "podcasts":
            self.stack.set_visible_child_name("podcasts")

    def show_local_podcasts(self) -> None:
        self.library_page.show_collection("podcast")
        self.stack.set_visible_child_name("library")

    def _soon(self, title: str, icon: str) -> Gtk.Widget:
        page = Adw.StatusPage(title=title, description="This page comes in the next round of the GTK version.")
        page.set_paintable(None)
        page.set_child(icon_widget(icon, 96))
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(page)
        return view

    # ---- actions used by the pages ----------------------------------------------------------
    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text))

    def play(self, item, queue: list[str]) -> None:
        if not item.exists:
            self.toast(f"“{item.title}” can’t be found. Is its drive connected?")
            return
        self.nav.push(PlayerPage(self, item, queue))

    def media_command(self, cmd: str) -> bool:
        p = self.player
        if p is None:
            if self.twitch_page.phase == "playing" and not self.music.active:
                if cmd == "playpause":
                    self.twitch_page.toggle_play()
                elif cmd == "pause":
                    self.twitch_page.pause()
            elif self.pod.active and not self.music.active:
                if cmd == "playpause":
                    self.pod.toggle()
                elif cmd == "pause":
                    self.pod.pause()
            elif self.music.active:
                self.music.command(cmd)
            return False
        m = p.media
        if cmd == "playpause":
            p.toggle()
        elif cmd == "play":
            if m:
                m.set_playing(True)
        elif cmd == "pause":
            if m:
                m.set_playing(False)
        elif cmd == "next":
            p.step(1)
        elif cmd == "previous":
            p.step(-1)
        elif cmd == "stop":
            self.nav.pop()
        return False

    def _pushed(self, nav) -> None:
        if isinstance(nav.get_visible_page(), PlayerPage):      # a video's sound takes over from the music and from Shorts
            self.music.pause()
            self.pod.pause()
            self.shorts_page.stop()
            self.twitch_page.pause()

    def open_now_playing(self) -> None:
        """The song that is playing, big, in the window's content area (the sidebar and the bar stay)."""
        if self.music.active and self.stack.get_visible_child_name() != "nowplaying":
            self._before = self.stack.get_visible_child_name()
            self.stack.set_visible_child_name("nowplaying")
            self.music.changed()

    def close_now_playing(self) -> None:
        if self.stack.get_visible_child_name() == "nowplaying":
            self.stack.set_visible_child_name(getattr(self, "_before", "") or "library")
            self.music.changed()

    def toggle_now_playing(self) -> None:
        if self.stack.get_visible_child_name() == "nowplaying":
            self.close_now_playing()
        else:
            self.open_now_playing()

    def play_video(self, item) -> None:
        """A YouTube video that is ready to play."""
        self.nav.push(PlayerPage(self, item, [item.id], hooks=self.yt))

    def play_live(self, item) -> None:
        """A channel, full size."""
        self.live_page.stop_preview()
        self.nav.push(PlayerPage(self, item, [item.id], hooks=self.live))

    def play_torrent(self, item) -> None:
        """A video of the open torrent that has enough of it to start."""
        self.nav.push(PlayerPage(self, item, [item.id], hooks=self.torrents))

    def add_paths(self, paths: list[str]) -> None:
        """Add files or folders to the library without freezing the window while they are read, then look up artwork."""
        self.toast("Adding…")

        def work():
            new, skipped = self.lib.add_paths(paths)
            GLib.idle_add(self.library_page.refresh)
            if not new:
                GLib.idle_add(self.toast, "Nothing new to add. Those files are unsupported or already in the library.")
                return
            shows = len({i.show_key for i in new if i.show_key})
            GLib.idle_add(self.toast, f"Added {len(new)}" + (f" ({skipped} skipped)" if skipped else "")
                          + (". Looking up episode names and artwork…" if shows else ". Looking for cover art…"))
            self.enrich(new)
        threading.Thread(target=work, daemon=True).start()

    def enrich(self, items, force_shows: bool = False, quiet: bool = False) -> None:
        """Look up episode names and artwork for these items (call from a worker thread)."""
        from ..core import artwork
        rep = artwork.enrich(self.lib, items, notify=lambda: GLib.idle_add(self.library_page.refresh), force_shows=force_shows)
        GLib.idle_add(self.library_page.refresh)
        if not quiet:
            GLib.idle_add(self.toast, rep.message())

    def work(self, fn) -> None:
        threading.Thread(target=fn, daemon=True).start()
