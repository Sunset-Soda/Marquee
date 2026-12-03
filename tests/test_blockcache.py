import os
import urllib.request

from marquee.core import streamproxy as sp


class FakeResp:
    def __init__(self, data, a, total):
        self._d, self.headers = data, {"Content-Range": f"bytes {a}-{a + len(data) - 1}/{total}", "Content-Type": "video/mp4"}
        self._i = 0

    def read(self, n):
        c = self._d[self._i:self._i + n]
        self._i += len(c)
        return c

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def make(total, cap=None):
    blob = os.urandom(total)
    calls = []

    def opener(url, headers, timeout):
        a, b = headers["Range"].split("=")[1].split("-")
        a, b = int(a), min(int(b), total - 1)
        if cap:
            b = min(b, a + cap - 1)               # a source that answers less than asked
        calls.append((a, b))
        return FakeResp(blob[a:b + 1], a, total)
    return blob, calls, opener


def test_cache_serves_small_jumping_reads_from_few_requests():
    total = int(sp.BLOCK * 3.5)
    blob, calls, opener = make(total)
    cache = sp.BlockCache("u", {}, opener)
    s = sp.StreamProxy()
    token_url = s.add("http://x/", {}, buffered=True)
    entry = next(iter(s._server.entries.values()))
    entry[1].opener = opener
    entry[1].url = "u"
    reads = [(1_671_484, 1_700_000), (1_637_886, 1_650_000), (2_000_000, 2_100_000), (0, 10), (total - 100, total - 1)]
    for a, b in reads:
        req = urllib.request.Request(token_url, headers={"Range": f"bytes={a}-{b}"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 206
            assert r.read() == blob[a:b + 1]
    import time
    time.sleep(0.3)
    assert len(calls) <= 8                          # not one request per read
    s._server.shutdown()
    assert cache.size() == total


def test_cache_whole_file_and_short_answers():
    total = sp.BLOCK + 5000
    blob, calls, opener = make(total, cap=300_000)  # the source gives 300 KB at a time
    cache = sp.BlockCache("u", {}, opener)
    got = b"".join(cache.get(n) for n in range(2))
    assert got == blob


def test_passthrough_needs_ffmpeg(monkeypatch):
    import pytest
    monkeypatch.setattr(sp, "ffmpeg_path", lambda: None)
    with pytest.raises(RuntimeError):
        sp.StreamProxy().passthrough("http://example.com/a.m3u8")


def test_passthrough_gives_a_local_stream_address(monkeypatch):
    monkeypatch.setattr(sp, "ffmpeg_path", lambda: "/bin/true")
    s = sp.StreamProxy()
    url = s.passthrough("http://example.com/a.m3u8")
    assert url.startswith("http://127.0.0.1:") and url.endswith("/live.ts")
    s._server.shutdown()
