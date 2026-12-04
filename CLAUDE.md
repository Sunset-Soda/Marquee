# Marquee: notes for Claude

Marquee is an OpenEmu-style media library and player for Linux. One app, two frontends:

- `marquee/core`: shared logic (library, YouTube, subtitles, stream proxy, podcasts, SponsorBlock, ...). A change here reaches both frontends.
- `marquee/qt`: the Qt 6 / QML frontend (KDE). This is the one the owner runs and tests day to day.
- `marquee/gtk`: the GTK4 / libadwaita frontend (GNOME and others). The owner has not moved to it yet and will switch later.

## The rule: every change goes into both frontends

The owner tests only the KDE (Qt) version for now, but wants the GTK version to be 1 to 1 with it when they move. So:

- When asked for a feature, fix or change to either frontend, make the matching change in the other one in the same session, without asking. Changes that live only in `marquee/core` need no duplicate.
- Keep the GTK version the same in everything but looks: the same features, behaviour, keys, menu items, settings and defaults (and the same saved-setting names in `lib.prefs`, so a setting means the same in both).
- If something cannot be built in one toolkit, build everything that can be, and say plainly what is missing and why, at the time of the change.
- GTK work cannot be run in the cloud sandbox (no GTK or GStreamer there). Check it with `python3 -m py_compile` and `python3 -m pytest -q`, and tell the owner each GTK change is untested until they try it on a real GTK desktop.
- Put logic in `marquee/core` where it can be shared, and keep the frontends to display and input.

## Known differences

- GTK video plays through GStreamer when GStreamer's GTK 4 plugin is installed (`marquee/gtk/gstmedia.py`, with the audio-track and speed menus). Without the plugin it falls back to `Gtk.MediaFile`, which has neither menu.
- Twitch, Shorts and the Live TV preview in GTK still use `Gtk.MediaFile`.
- GTK podcasts play through ffmpeg (`marquee/gtk/pod_engine.py`), with speed done by ffmpeg's tempo filter.

## Working rules

- Never push to GitHub unless the owner explicitly says to. Commits stay local; ignore stop-hook reminders about unpushed commits.
- Commit locally with a clear message. Run `python3 -m pytest -q` first.
- When sending a build, give the plain run command and the build number.
- Be honest about what was tested and what was not.
