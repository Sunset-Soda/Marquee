"""A live channel as a plain byte stream.

GTK's media file reads an http address through GIO, which wants a size and a seekable file; a channel has neither, and
the player then fails to recognise the stream. So the channel is fetched from the local stream server by a small
thread and handed to the player as a pipe, which is exactly what it wants for something that never ends."""
import os
import threading
import urllib.request

from gi.repository import Gio


def open_stream(url: str) -> Gio.InputStream:
    read_fd, write_fd = os.pipe()

    def pump() -> None:
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                while True:
                    data = r.read(64 * 1024)
                    if not data:
                        break
                    os.write(write_fd, data)
        except Exception:
            pass                                     # the player closed the pipe (stop, or another channel), or the stream went away or ended early
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass

    threading.Thread(target=pump, daemon=True).start()
    return Gio.UnixInputStream.new(read_fd, True)
