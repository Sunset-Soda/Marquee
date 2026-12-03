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
        self.prio = {}
        self.prios = None
        self.meta = True

    def status(self): return SimpleNamespace(has_metadata=self.meta, progress=0.5, num_peers=3, download_rate=1000.0, upload_rate=0.0, state="downloading")
    def torrent_file(self): return SimpleNamespace(files=lambda: self.fs, piece_length=lambda: self.pl)
    def prioritize_files(self, p): self.prios = p
    def set_flags(self, f): pass
    def set_piece_deadline(self, p, ms): self.deadlines[p] = ms
    def piece_priority(self, p, v): self.prio[p] = v
    def have_piece(self, p): return p in self.have


def make(files, pl=1000):
    folder = Path(tempfile.mkdtemp())
    h = FakeHandle(files, pl)
    lt = SimpleNamespace(torrent_flags=SimpleNamespace(sequential_download=1))
    ses = SimpleNamespace(remove_torrent=lambda h: None)
    t = torrents.Torrent(lt, ses, h, folder)
    return t, h, folder


class TorrentTests(unittest.TestCase):
    def test_lists_videos_in_episode_order(self):
        t, h, _ = make([("Show/ep10.mkv", 100), ("Show/ep2.mkv", 100), ("Show/readme.txt", 5), ("Show/ep1.mp4", 100)])
        t.wait_metadata(1)
        self.assertEqual([v["name"] for v in t.videos()], ["ep1.mp4", "ep2.mkv", "ep10.mkv"])

    def test_next_and_previous_follow_the_list(self):
        t, h, _ = make([("S/ep2.mkv", 100), ("S/ep10.mkv", 100), ("S/ep1.mkv", 100), ("S/x.nfo", 1)])
        t.wait_metadata(1)
        self.assertEqual(t.neighbor(2, 1), 0)             # ep1 -> ep2
        self.assertEqual(t.neighbor(0, 1), 1)             # ep2 -> ep10
        self.assertIsNone(t.neighbor(1, 1))
        self.assertIsNone(t.neighbor(2, -1))

    def test_the_next_files_start_and_end_are_fetched_ahead(self):
        t, h, _ = make([("a.mp4", 20_000_000), ("b.mp4", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        t.select(0)
        t.prefetch(1)
        self.assertEqual(h.prio[20], 5)                   # b starts at piece 20
        self.assertEqual(h.prio[39], 5)                   # and ends at piece 39
        self.assertNotIn(30, h.prio)                      # the middle waits its turn

    def test_choosing_downloads_only_that_file_and_its_start_first(self):
        t, h, _ = make([("n.nfo", 500), ("a.mkv", 20000), ("b.mkv", 20000)])
        t.wait_metadata(1)
        sel = t.select(2)
        self.assertEqual(h.prios, [0, 0, 4])
        self.assertEqual(sel.name, "b.mkv")
        self.assertIn(20, h.deadlines)                   # b starts at byte 20500: piece 20
        self.assertIn(40, h.deadlines)                   # its last piece, for an index kept at the end
        self.assertEqual(h.prio[40], 7)                  # and asked for before everything else
        self.assertEqual(h.prio[20], 7)

    def test_switching_files_stops_the_old_one(self):
        t, h, _ = make([("a.mkv", 5000), ("b.mkv", 5000)])
        t.wait_metadata(1)
        first = t.select(0)
        threading.Timer(0.2, lambda: t.select(1)).start()
        self.assertFalse(first.wait(0, 100))             # the first file gave up when the second was chosen

    def test_the_player_is_not_opened_until_the_end_has_arrived_too(self):
        t, h, _ = make([("movie.mp4", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        sel = t.select(0)
        h.have.update(range(0, 9))                        # the start (8 MB and a bit) is there
        self.assertFalse(sel.buffered())
        h.have.update({17, 18, 19})                       # the last 2 MiB
        self.assertTrue(sel.buffered())

    def test_an_mkv_opens_without_its_end(self):
        t, h, _ = make([("movie.mkv", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        sel = t.select(0)
        h.have.update(range(0, 9))
        self.assertTrue(sel.buffered())
        self.assertNotIn(19, h.prio)                      # and the end is not asked for first

    def test_an_mp4_with_its_index_up_front_opens_without_its_end(self):
        def box(kind, body=b""):
            return (8 + len(body)).to_bytes(4, "big") + kind + body
        up_front = box(b"ftyp", b"isom" * 4) + box(b"moov", b"x" * 100) + box(b"mdat", b"y" * 1000)
        at_end = box(b"ftyp", b"isom" * 4) + box(b"mdat", b"y" * 1000) + box(b"moov", b"x" * 100)
        for data, tail_needed in ((up_front, False), (at_end, True)):
            t, h, folder = make([("movie.mp4", 20_000_000)], pl=1_000_000)
            t.wait_metadata(1)
            sel = t.select(0)
            (folder / "movie.mp4").write_bytes(data)
            h.have.update(range(0, 9))                    # only the start has arrived
            self.assertEqual(sel.buffered(), not tail_needed)
            h.have.update({17, 18, 19})
            self.assertTrue(sel.buffered())

    def test_wait_returns_when_pieces_arrive(self):
        t, h, _ = make([("movie.mkv", 5000)])
        t.wait_metadata(1)
        sel = t.select(0)
        threading.Timer(0.2, lambda: h.have.update({0, 1})).start()
        self.assertTrue(sel.wait(0, 1500))
        self.assertFalse(sel.have(2500, 10))

    def test_wait_gives_up_when_stopped(self):
        t, h, _ = make([("movie.mkv", 5000)])
        t.wait_metadata(1)
        sel = t.select(0)
        threading.Timer(0.2, t.stop).start()
        self.assertFalse(sel.wait(0, 100))

    def test_served_bytes_come_only_from_arrived_pieces(self):
        t, h, folder = make([("movie.mkv", 3000)])
        t.wait_metadata(1)
        sel = t.select(0)
        data = bytes(range(256)) * 12
        (folder / "movie.mkv").write_bytes(data[:3000])
        h.have.update({0, 1, 2})
        px = StreamProxy()
        try:
            url = px.add_file(sel.path, sel.size, None, sel)
            req = urllib.request.Request(url, headers={"Range": "bytes=1000-2999"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.read(), data[1000:3000])
        finally:
            px.stop()


class AlwaysTailTests(unittest.TestCase):
    def test_always_tail_waits_for_the_end_of_an_mkv(self):
        t, h, _ = make([("S/ep.mkv", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        sel = t.select(0)
        h.have = set(range(0, 9))                          # the whole start, none of the end
        self.assertTrue(sel.buffered())                    # an mkv alone doesn't need the end
        t.always_tail = True
        self.assertFalse(sel.buffered())
        h.have |= {17, 18, 19}
        self.assertTrue(sel.buffered())

    def test_start_progress_moves_and_is_not_full_before_ready(self):
        t, h, _ = make([("S/ep.mkv", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        t.always_tail = True
        sel = t.select(0)
        h.file_progress = lambda: [3_000_000]
        have, need = sel.start_progress()
        self.assertEqual((have, need), (3_000_000, torrents.HEAD_BYTES + torrents.TAIL_BYTES))
        h.file_progress = lambda: [20_000_000]
        have, need = sel.start_progress()
        self.assertEqual(have, need - 1)                   # nothing has really arrived by piece


if __name__ == "__main__":
    unittest.main()

    def test_smaller_head_opens_sooner(self):
        t, h, _ = make([("S/ep.mkv", 20_000_000)], pl=1_000_000)
        t.wait_metadata(1)
        t.head_bytes = 2 * 1024 * 1024
        sel = t.select(0)
        h.have = {0, 1, 2}                                  # 2 MiB reaches into piece 2
        self.assertTrue(sel.buffered())
        h.have = {0, 1}
        self.assertFalse(sel.buffered())
