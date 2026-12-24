"""Speaks the iPhone app's protocol with a generated clip.

The clip is a moving test pattern that flashes white for 100 ms each second, exactly when a
1 kHz beep plays, so that audio/video sync can be measured.
Run by hand:  python tests/fake_phone.py 7799   then   python -m wiredlens --connect 127.0.0.1:7799"""
import json
import math
import socket
import struct
import sys
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from wiredlens import ffmpeg, protocol
from wiredlens.link import now_us

CLOCK_SKEW_US = 123_456_789_000  # the phone's clock is unrelated to the laptop's
BEEP = struct.pack("<4800h", *(int(12000 * math.sin(2 * math.pi * 1000 * i / 48000)) for i in range(4800)))
SECOND = BEEP + bytes(2 * 48000 - len(BEEP))


@lru_cache
def make_clip(w, h, fps, codec):
    """Returns (avcC/hvcC record, two seconds of frames)."""
    if codec == "hevc":
        args = ["-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-x265-params",
                f"log-level=error:bframes=0:keyint={fps}:min-keyint={fps}:scenecut=0:open-gop=0"]
    else:
        args = ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", str(fps), "-sc_threshold", "0"]
    with tempfile.TemporaryDirectory(prefix="wiredlens-") as d:
        path = Path(d) / "clip.mp4"
        ffmpeg.run(["-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r={fps}:d=2", "-vf",
                    "drawbox=c=white:t=fill:enable='lt(mod(t,1),0.0999)',format=yuv420p", *args,
                    "-movflags", "frag_every_frame+empty_moov+default_base_moof", str(path)])
        data = path.read_bytes()
    record, frames, p = None, [], 0
    while p + 8 <= len(data):
        size, name = struct.unpack_from(">I4s", data, p)
        if name == b"mdat":
            frames.append(data[p + 8:p + size])
        elif name == b"moov":
            at = data.index(b"hvcC" if codec == "hevc" else b"avcC", p)
            record = data[at + 4:at - 4 + int.from_bytes(data[at - 4:at], "big")]
        p += size
    assert record and len(frames) == fps * 2
    return record, frames


class FakePhone:
    def __init__(self, port=0):
        self._listener = socket.create_server(("127.0.0.1", port))
        self.port = self._listener.getsockname()[1]
        self.client = None
        self.requests = []
        self.recording = []
        self.focus = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                self.client = self._listener.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(self.client,), daemon=True).start()

    def _serve(self, sock):
        lock, stream, keyframe = threading.Lock(), threading.Event(), threading.Event()

        def send(message):
            with lock:
                sock.sendall(message)

        def formats(*items):
            return [{"width": w, "height": h, "fps": fps} for w, h, fps in items]
        uhd, fhd, hd = (3840, 2160, [24, 30]), (1920, 1080, [24, 30, 60]), (1280, 720, [30, 60])
        try:
            send(protocol.pack_json({"type": "hello", "version": 1, "name": "Simulated iPhone", "cameras": [
                {"id": "wide", "name": "Back Camera", "position": "back", "formats": formats(uhd, fhd, hd),
                 "manualFocus": True, "focusPoint": True},
                {"id": "wide@2x", "name": "Back Camera 2x", "position": "back", "formats": formats(uhd, fhd, hd),
                 "manualFocus": True, "focusPoint": True},
                {"id": "ultra", "name": "Back Ultra Wide Camera", "position": "back", "formats": formats(uhd, fhd, hd)},
                {"id": "front", "name": "Front Camera", "position": "front", "formats": formats(fhd, hd)}]}))
            with sock.makefile("rb") as f:
                while True:
                    m = json.loads(protocol.read(f)[1])
                    if m["type"] == "ping":
                        send(protocol.pack_json({"type": "pong", "id": m["id"], "t": now_us() + CLOCK_SKEW_US}))
                    elif m["type"] == "keyframe":
                        keyframe.set()
                    elif m["type"] == "focus":
                        self.focus.append(m)
                        if m["mode"] == "point" or (m["mode"] == "manual" and "position" not in m):
                            send(protocol.pack_json({"type": "focus", "position": 0.7}))
                    elif m["type"] == "recording":
                        self.recording.append(m["active"])
                    elif m["type"] in ("start", "stop"):
                        stream.set()
                        if m["type"] == "start":
                            self.requests.append(m)
                            stream = threading.Event()
                            threading.Thread(target=self._stream, args=(send, m, stream, keyframe), daemon=True).start()
        except OSError:
            pass
        finally:
            stream.set()

    @staticmethod
    def _stream(send, m, stopped, keyframe):
        w, h, fps = m["width"], m["height"], m["fps"]
        record, frames = make_clip(w, h, fps, m["codec"])
        try:
            if stopped.is_set():
                return
            send(protocol.pack(protocol.CONFIG, struct.pack(">BHH", 2 if m["codec"] == "hevc" else 1, w, h) + record))
            start, i, sample, first = now_us() + CLOCK_SKEW_US, 0, 0, 0
            while not stopped.is_set():
                t = i * 1_000_000 // fps
                time.sleep(max(0, start + t - now_us() - CLOCK_SKEW_US) / 1e6)
                if keyframe.is_set():  # restart the clip, which begins with a keyframe
                    keyframe.clear()
                    first = i
                n = (i - first) % len(frames)
                send(protocol.pack(protocol.VIDEO, struct.pack(">qB", start + t, n % fps == 0) + frames[n]))
                while sample * 1_000_000 // 48000 < t:
                    at = sample % 48000 * 2
                    pcm = SECOND[at:at + 2000]  # 1000 samples, so a second divides evenly
                    send(protocol.pack(protocol.AUDIO, struct.pack(">qIB", start + sample * 1_000_000 // 48000, 48000, 1) + pcm))
                    sample += 1000
                i += 1
        except OSError:
            pass

    def drop(self):
        """Pulls the cable."""
        self._listener.close()
        if self.client:
            self.client.shutdown(socket.SHUT_RDWR)

    def close(self):
        try:
            self.drop()
        except OSError:
            pass


if __name__ == "__main__":
    phone = FakePhone(int(sys.argv[1]) if len(sys.argv) > 1 else protocol.PORT)
    print(f"Simulated iPhone on 127.0.0.1:{phone.port}")
    threading.Event().wait()
