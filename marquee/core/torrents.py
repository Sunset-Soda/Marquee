"""Play your own torrents while they download: a magnet link or a .torrent file, the video you pick from it, read in order.

This is a plain client (no search, no site lists). It needs the libtorrent Python bindings
(Arch/CachyOS: `sudo pacman -S libtorrent-rasterbar`; Debian/Ubuntu: `python3-libtorrent`; Fedora: `rb_libtorrent-python3`).
The player is served through the local stream server (core/streamproxy.py), which asks `Torrent.wait()` for each stretch
of the file before reading it, so what plays is only ever data that has arrived and been checked."""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from pathlib import Path

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".flv", ".ogv"}
ISO_BASE = {".mp4", ".m4v", ".mov", ".3gp"}            # keep their index (the "moov" box) at the front or at the end: look and see
TAIL_FIRST = ISO_BASE | {".avi"}                       # containers that may need the end of the file; mkv, webm, ts, mpg, flv, wmv do not
TAIL_BYTES = 2 * 1024 * 1024           # the end of the file that must have arrived too
HEAD_BYTES = 8 * 1024 * 1024           # what must have arrived before the player is opened
AHEAD = 12                             # pieces after the one being read that are asked for urgently
INSTALL_HINT = ("Torrents need the libtorrent Python bindings. On Arch/CachyOS: sudo pacman -S libtorrent-rasterbar "
                "(Debian/Ubuntu: python3-libtorrent, Fedora: rb_libtorrent-python3).")


def load_libtorrent():
    """The libtorrent module, or None when it is not installed."""
    try:
        import libtorrent
        return libtorrent
    except Exception:
        return None


def available() -> bool:
    return load_libtorrent() is not None


def torrent_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "marquee" / "torrents"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _log(msg: str) -> None:
    print(f"[torrent] {msg}", file=sys.stderr, flush=True)


def natural_key(name: str):
    import re
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def may_need_tail(name: str) -> bool:
    return Path(name).suffix.lower() in TAIL_FIRST


def moov_first(path: str) -> bool:
    """For an MP4-style file whose start has arrived: is the index ("moov") before the video data ("mdat")? Then a player can
    open it without the end of the file. False when it is after it, or when this can't be told (then the end is waited for)."""
    try:
        with open(path, "rb") as f:
            data = f.read(1 << 20)
    except OSError:
        return False
    pos = 0
    while pos + 8 <= len(data):
        size = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        if kind == b"moov":
            return True
        if kind == b"mdat" or size == 0:
            return False
        if size == 1:
            if pos + 16 > len(data):
                return False
            size = int.from_bytes(data[pos + 8:pos + 16], "big")
        if size < 8:
            return False
        pos += size
    return False


def want_first(h, pieces, urgent_ms: int = 0) -> None:
    """Ask for these pieces before anything else: top priority, plus a deadline (either one may be missing in an old libtorrent)."""
    for n, p in enumerate(pieces):
        try:
            h.piece_priority(p, 7)
        except Exception:
            pass
        try:
            h.set_piece_deadline(p, urgent_ms + 40 * n)
        except Exception:
            pass


class Selection:
    """One file of a torrent being played: what the local server asks (`wait`) before it reads a stretch of that file."""

    def __init__(self, torrent: "Torrent", index: int, name: str, size: int, offset: int):
        self.t, self.index, self.name, self.size, self.offset = torrent, index, name, size, offset
        self.path = str(torrent.folder / name)
        self._stop = threading.Event()
        self._front: bool | None = None                  # for an MP4-style file: is its index at the front?

    def needs_tail(self) -> bool:
        """Must the end of the file be here before the player opens? (Call once the start has arrived.)
        A player that reads the end of any file at once (GStreamer does, for .mkv too) sets `always_tail` on the torrent."""
        if getattr(self.t, "always_tail", False):
            return True
        ext = Path(self.name).suffix.lower()
        if ext in ISO_BASE:
            if self._front is None:
                self._front = moov_first(self.path)
            return not self._front
        return ext in TAIL_FIRST

    def _pieces(self, start: int, length: int) -> tuple[int, int]:
        pl = self.t.piece_len
        return (self.offset + start) // pl, (self.offset + start + max(1, length) - 1) // pl

    def buffered(self) -> bool:
        """Enough of the beginning has arrived to open the player, and the end too for an .mp4 (which may keep its index
        there, and a player that has to wait for it gives up)."""
        a, b = self._pieces(0, min(self.size, self.t.head_bytes))
        if not all(self.t.h.have_piece(p) for p in range(a, b + 1)):
            return False
        if self.needs_tail():
            c, d = self._pieces(max(0, self.size - TAIL_BYTES), min(self.size, TAIL_BYTES))
            return all(self.t.h.have_piece(p) for p in range(c, d + 1))
        return True

    def start_progress(self) -> tuple[int, int]:
        """(bytes that have arrived of what is needed before the player opens, that many bytes), for a progress bar.
        Counts the pieces still arriving too, so the bar moves while a big piece is on its way."""
        head = min(self.size, self.t.head_bytes)
        need = head + (min(self.size, TAIL_BYTES) if self.needs_tail() else 0)
        try:
            have = int(self.t.h.file_progress()[self.index])
        except Exception:                                # an older libtorrent: whole pieces only
            pl = self.t.piece_len
            a, b = self._pieces(0, head)
            have = sum(pl for p in range(a, b + 1) if self.t.h.have_piece(p))
        have = min(have, need)
        if have >= need and not self.buffered():
            have = need - 1                              # never full before it really is
        return have, need

    def missing(self) -> str:
        """Which of the pieces needed to open the player have not arrived (for the log)."""
        a, b = self._pieces(0, min(self.size, self.t.head_bytes))
        c, d = self._pieces(max(0, self.size - TAIL_BYTES), min(self.size, TAIL_BYTES))
        h = self.t.h
        mh = [p for p in range(a, b + 1) if not h.have_piece(p)]
        mt = [p for p in range(c, d + 1) if not h.have_piece(p)]
        head_here = not mh
        end = ("end not needed" if head_here and not self.needs_tail() else f"end {len(mt)}/{d - c + 1} missing"
               if may_need_tail(self.name) else "end not needed")
        return f"start {len(mh)}/{b - a + 1} pieces missing, {end}"

    def have(self, start: int, length: int) -> bool:
        a, b = self._pieces(start, length)
        return all(self.t.h.have_piece(p) for p in range(a, b + 1))

    def wait(self, start: int, length: int) -> bool:
        """Block until bytes start..start+length of the file have arrived, asking for them (and what follows) first.
        False if this file or the torrent was stopped while waiting."""
        h = self.t.h
        a, b = self._pieces(start, length)
        last = (self.offset + self.size - 1) // self.t.piece_len
        want_first(h, [p for p in range(a, min(last, b + AHEAD) + 1) if not h.have_piece(p)])
        began, said = time.time(), 0.0
        while not (self._stop.is_set() or self.t._stop.is_set()):
            if all(h.have_piece(p) for p in range(a, b + 1)):
                return True
            if time.time() - began > 3 and time.time() - said > 5:
                said = time.time()
                missing = [p for p in range(a, b + 1) if not h.have_piece(p)]
                _log(f"waiting {time.time() - began:.0f}s for byte {start} of {self.name.rsplit('/', 1)[-1]}: "
                     f"{len(missing)} piece(s) missing, from {missing[0]}")
            time.sleep(0.05)
        return False

    def stop(self) -> None:
        self._stop.set()


class Torrent:
    """One torrent: its videos are listed, you pick one, and only that one downloads.
    `handle` is a libtorrent torrent_handle (anything with the same few methods works in tests)."""

    def __init__(self, lt, session, handle, folder: Path):
        self.lt, self.session, self.h, self.folder = lt, session, handle, folder
        self.piece_len = 1
        self.files: list[tuple[str, int, int]] = []     # (name, size, offset) for every file in the torrent
        self.current: Selection | None = None
        self.head_bytes = HEAD_BYTES                    # how much of the start must be here before the player opens
        self.always_tail = False                        # open only once the end of the file is here too, whatever the format
        self._stop = threading.Event()

    # ---- the file list ----------------------------------------------------------------
    def wait_metadata(self, timeout: float = 180.0) -> bool:
        end = time.time() + timeout
        while time.time() < end and not self._stop.is_set():
            if self.h.status().has_metadata:
                self._read_info()
                return True
            time.sleep(0.25)
        return False

    def _info(self):
        return self.h.torrent_file() if hasattr(self.h, "torrent_file") else self.h.get_torrent_info()

    def _read_info(self) -> None:
        ti = self._info()
        fs = ti.files()
        self.files = [(fs.file_path(i), fs.file_size(i), fs.file_offset(i)) for i in range(fs.num_files())]
        self.piece_len = max(1, ti.piece_length())
        if not self.files:
            raise RuntimeError("That torrent has no files in it.")

    def videos(self) -> list[dict]:
        """The videos in the torrent, in natural order (episode 2 before episode 10). Every file when none is a video."""
        rows = [{"index": i, "name": n.rsplit("/", 1)[-1], "path": n, "size": sz}
                for i, (n, sz, _) in enumerate(self.files) if Path(n).suffix.lower() in VIDEO]
        if not rows:
            rows = [{"index": i, "name": n.rsplit("/", 1)[-1], "path": n, "size": sz} for i, (n, sz, _) in enumerate(self.files)]
        return sorted(rows, key=lambda r: natural_key(r["path"]))

    def neighbor(self, index: int, delta: int) -> int | None:
        """The file after (delta 1) or before (delta -1) this one in the list the page shows, or None at either end."""
        order = [v["index"] for v in self.videos()]
        if index not in order:
            return None
        at = order.index(index) + delta
        return order[at] if 0 <= at < len(order) else None

    def prefetch(self, index: int) -> None:
        """Quietly fetch the start and end of another file while this one plays, so it can open at once when it is next.
        Priority 5: after what is playing (7), before the rest of the file in order (4)."""
        name, size, offset = self.files[index]
        first, last = offset // self.piece_len, (offset + max(1, size) - 1) // self.piece_len
        head = range(first, min(last, first + max(2, self.head_bytes // self.piece_len)) + 1)
        tail = range(max(first, (offset + max(0, size - TAIL_BYTES)) // self.piece_len), last + 1)
        for p in sorted(set(head) | (set(tail) if may_need_tail(name) else set())):
            if not self.h.have_piece(p):
                try:
                    self.h.piece_priority(p, 5)
                except Exception:
                    pass

    def select(self, index: int) -> Selection:
        """Start downloading this file (and only this one), the beginning of it first."""
        name, size, offset = self.files[index]
        if self.current:
            self.current.stop()
        prios = [0] * len(self.files)
        prios[index] = 4
        self.h.prioritize_files(prios)
        try:
            self.h.set_flags(self.lt.torrent_flags.sequential_download)
        except Exception:
            pass
        sel = self.current = Selection(self, index, name, size, offset)
        first, last = offset // self.piece_len, (offset + max(1, size) - 1) // self.piece_len
        head = list(range(first, min(last, first + max(2, self.head_bytes // self.piece_len)) + 1))
        tail = list(range(max(first, (offset + max(0, size - TAIL_BYTES)) // self.piece_len), last + 1))  # an .mp4 keeps its index here
        want_first(self.h, head)
        if may_need_tail(name):
            want_first(self.h, [p for p in tail if p not in head], 100)
        return sel

    def status(self) -> dict:
        s = self.h.status()
        return {"state": str(getattr(s, "state", "")), "peers": int(getattr(s, "num_peers", 0)),
                "down": float(getattr(s, "download_rate", 0.0)), "up": float(getattr(s, "upload_rate", 0.0)),
                "progress": float(getattr(s, "progress", 0.0))}

    def stop(self, delete: bool = True) -> None:
        self._stop.set()
        try:
            self.session.remove_torrent(self.h)
        except Exception:
            pass
        if delete:
            shutil.rmtree(self.folder, ignore_errors=True)


class Engine:
    """One libtorrent session that plays one torrent at a time."""

    def __init__(self, lt=None):
        self.lt = lt or load_libtorrent()
        self._ses = None
        self.current: Torrent | None = None

    def _session(self):
        if self._ses is None:
            self._ses = self.lt.session({"listen_interfaces": "0.0.0.0:6881,[::]:6881"})
        return self._ses

    def open(self, source: str) -> Torrent:
        """Start a magnet link or a .torrent file (a path). Call `wait_metadata()` on what comes back."""
        if self.lt is None:
            raise RuntimeError(INSTALL_HINT)
        self.close()
        lt, source = self.lt, source.strip()
        folder = torrent_dir() / f"t{int(time.time())}"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if source.lower().startswith("magnet:"):
                params = lt.parse_magnet_uri(source)
            else:
                path = Path(source.replace("file://", "")).expanduser()
                if not path.is_file():
                    raise RuntimeError("That is neither a magnet link nor a .torrent file.")
                params = lt.add_torrent_params()
                params.ti = lt.torrent_info(str(path))
            params.save_path = str(folder)
            ses = self._session()
            handle = ses.add_torrent(params)
        except RuntimeError:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        except Exception as e:
            shutil.rmtree(folder, ignore_errors=True)
            raise RuntimeError(f"Couldn’t open that torrent ({str(e)[:80]}).")
        self.current = Torrent(lt, ses, handle, folder)
        return self.current

    def close(self) -> None:
        if self.current:
            self.current.stop()
            self.current = None
