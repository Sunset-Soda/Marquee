"""Play your own torrents while they download: a magnet link or a .torrent file, the biggest video in it, read in order.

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


def pick_video(files: list[tuple[str, int]]) -> int:
    """The index of the file to play: the biggest video, else the biggest file."""
    best, best_size = -1, -1
    for i, (name, size) in enumerate(files):
        if Path(name).suffix.lower() in VIDEO and size > best_size:
            best, best_size = i, size
    if best >= 0:
        return best
    return max(range(len(files)), key=lambda i: files[i][1]) if files else -1


def _log(msg: str) -> None:
    print(f"[torrent] {msg}", file=sys.stderr, flush=True)


class Torrent:
    """One torrent being played. `handle` is a libtorrent torrent_handle (anything with the same few methods works in tests)."""

    def __init__(self, lt, session, handle, folder: Path):
        self.lt, self.session, self.h, self.folder = lt, session, handle, folder
        self.index = -1
        self.name = ""
        self.size = 0
        self.offset = 0                  # where the chosen file starts, counted over the whole torrent
        self.piece_len = 1
        self.path = ""
        self._stop = threading.Event()
        self.error = ""

    # ---- setting up -----------------------------------------------------------------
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
        files = [(fs.file_path(i), fs.file_size(i)) for i in range(fs.num_files())]
        self.index = pick_video(files)
        if self.index < 0:
            raise RuntimeError("That torrent has no files in it.")
        self.name, self.size = files[self.index]
        self.offset = fs.file_offset(self.index)
        self.piece_len = max(1, ti.piece_length())
        self.path = str(self.folder / self.name)
        prios = [0] * len(files)
        prios[self.index] = 4                          # skip every other file in the torrent
        self.h.prioritize_files(prios)
        try:
            self.h.set_flags(self.lt.torrent_flags.sequential_download)
        except Exception:
            pass
        last = (self.offset + self.size - 1) // self.piece_len
        first = self.offset // self.piece_len
        for n, p in enumerate(range(first, min(last, first + max(2, HEAD_BYTES // self.piece_len)) + 1)):
            self.h.set_piece_deadline(p, 50 * n)
        self.h.set_piece_deadline(last, 100)           # an .mp4 may keep its index at the end

    # ---- reading ------------------------------------------------------------------------
    def _pieces(self, start: int, length: int) -> tuple[int, int]:
        a = (self.offset + start) // self.piece_len
        b = (self.offset + start + max(1, length) - 1) // self.piece_len
        return a, b

    def buffered(self) -> bool:
        """Enough of the beginning has arrived to open the player."""
        a, b = self._pieces(0, min(self.size, HEAD_BYTES))
        return all(self.h.have_piece(p) for p in range(a, b + 1))

    def have(self, start: int, length: int) -> bool:
        a, b = self._pieces(start, length)
        return all(self.h.have_piece(p) for p in range(a, b + 1))

    def wait(self, start: int, length: int) -> bool:
        """Block until bytes start..start+length of the file have arrived, asking for them (and what follows) first.
        False if the torrent was stopped while waiting."""
        a, b = self._pieces(start, length)
        last = (self.offset + self.size - 1) // self.piece_len
        for n, p in enumerate(range(a, min(last, b + AHEAD) + 1)):
            if not self.h.have_piece(p):
                self.h.set_piece_deadline(p, 40 * n)
        while not self._stop.is_set():
            if all(self.h.have_piece(p) for p in range(a, b + 1)):
                return True
            time.sleep(0.05)
        return False

    def status(self) -> dict:
        s = self.h.status()
        done = 0
        try:
            done = self.size * float(s.progress) if s.progress is not None else 0
        except Exception:
            pass
        return {"state": str(getattr(s, "state", "")), "peers": int(getattr(s, "num_peers", 0)),
                "down": float(getattr(s, "download_rate", 0.0)), "up": float(getattr(s, "upload_rate", 0.0)),
                "progress": float(getattr(s, "progress", 0.0)), "name": self.name, "size": self.size, "done": done}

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
