import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from marquee.core import torrents
from marquee.core.streamproxy import StreamProxy


class FakeFiles:
    def __init__(self, files):
        self.f = files
        self.offs = [sum(s for _, s in files[:i]) for i in range(len(files))]

    def num_files(self): return len(self.f)
    def file_path(self, i): return self.f[i][0]
    def file_size(self, i): return self.f[i][1]
    def file_offset(self, i): return self.offs[i]


class FakeHandle:
    def __init__(self, files, piece_len):
        self.fs, self.pl = FakeFiles(files), piece_len
        self.have = set()
        self.deadlines = {}
        self.prios = None
        self.meta = True

    def status(self): return SimpleNamespace(has_metadata=self.meta, progress=0.5, num_peers=3, download_rate=1000.0, upload_rate=0.0, state="downloading")
    def torrent_file(self): return SimpleNamespace(files=lambda: self.fs, piece_length=lambda: self.pl)
    def prioritize_files(self, p): self.prios = p
    def set_flags(self, f): pass
    def set_piece_deadline(self, p, ms): self.deadlines[p] = ms
    def have_piece(self, p): return p in self.have


def make(files, pl=1000):
    folder = Path(tempfile.mkdtemp())
    h = FakeHandle(files, pl)
    lt = SimpleNamespace(torrent_flags=SimpleNamespace(sequential_download=1))
    ses = SimpleNamespace(remove_torrent=lambda h: None)
    t = torrents.Torrent(lt, ses, h, folder)
    return t, h, folder


class PickTests(unittest.TestCase):
    def test_biggest_video(self):
        self.assertEqual(torrents.pick_video([("a.nfo", 10), ("m.mkv", 500), ("s.mp4", 50), ("x.iso", 9000)]), 1)

    def test_no_video_takes_biggest(self):
        self.assertEqual(torrents.pick_video([("a.txt", 10), ("b.bin", 20)]), 1)


class TorrentTests(unittest.TestCase):
    def test_only_the_video_is_asked_for_and_the_start_first(self):
        t, h, _ = make([("n.nfo", 500), ("movie.mkv", 20000)])
        self.assertTrue(t.wait_metadata(1))
        self.assertEqual(t.name, "movie.mkv")
        self.assertEqual(h.prios, [0, 4])
        self.assertIn(0, h.deadlines)                    # piece 0 is the file's offset 500 // 1000 = 0
        self.assertIn(20, h.deadlines)                   # the last piece, for an index kept at the end

    def test_wait_returns_when_pieces_arrive(self):
        t, h, _ = make([("movie.mkv", 5000)])
        t.wait_metadata(1)
        threading.Timer(0.2, lambda: h.have.update({0, 1})).start()
        self.assertTrue(t.wait(0, 1500))
        self.assertFalse(t.have(2500, 10))

    def test_wait_gives_up_when_stopped(self):
        t, h, _ = make([("movie.mkv", 5000)])
        t.wait_metadata(1)
        threading.Timer(0.2, t.stop).start()
        self.assertFalse(t.wait(0, 100))

    def test_served_bytes_come_only_from_arrived_pieces(self):
        t, h, folder = make([("movie.mkv", 3000)])
        t.wait_metadata(1)
        data = bytes(range(256)) * 12                     # 3072 bytes; the file is 3000
        (folder / "movie.mkv").write_bytes(data[:3000])
        h.have.update({0, 1, 2})
        px = StreamProxy()
        try:
            url = px.add_file(t.path, t.size, None, t)
            req = urllib.request.Request(url, headers={"Range": "bytes=1000-2999"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.read(), data[1000:3000])
        finally:
            px.stop()


if __name__ == "__main__":
    unittest.main()
