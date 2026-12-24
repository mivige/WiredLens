"""Streams H.264/HEVC and PCM into Matroska with exact timestamps.

The file stays playable if the app or the cable dies mid-recording."""
import struct

from .protocol import VideoConfig

TICK_US = 100  # 0.1 ms timestamps
UNKNOWN_SIZE = b"\x01" + b"\xff" * 7


def _id(i: int) -> bytes:
    return i.to_bytes((i.bit_length() + 7) // 8, "big")


def _size(n: int) -> bytes:
    return (n | 1 << 56).to_bytes(8, "big")


def _el(i: int, *children: bytes) -> bytes:
    data = b"".join(children)
    return _id(i) + _size(len(data)) + data


def _uint(i: int, v: int) -> bytes:
    return _el(i, v.to_bytes(8, "big"))


class MkvWriter:
    def __init__(self, path, video: VideoConfig, rate: int, channels: int):
        self._cluster = None
        self.bytes_written = 0
        self._file = open(path, "xb", buffering=1 << 20)
        codec = b"V_MPEGH/ISO/HEVC" if video.codec == "hevc" else b"V_MPEG4/ISO/AVC"
        self._write(
            _el(0x1A45DFA3, _uint(0x4286, 1), _uint(0x42F7, 1), _uint(0x42F2, 4), _uint(0x42F3, 8),
                _el(0x4282, b"matroska"), _uint(0x4287, 4), _uint(0x4285, 2)),
            _id(0x18538067), UNKNOWN_SIZE,
            _el(0x1549A966, _uint(0x2AD7B1, TICK_US * 1000), _el(0x4D80, b"OpenCamera"), _el(0x5741, b"OpenCamera")),
            _el(0x1654AE6B,
                _el(0xAE, _uint(0xD7, 1), _uint(0x73C5, 1), _uint(0x83, 1), _uint(0x9C, 0), _el(0x86, codec),
                    _el(0x63A2, video.record), _el(0xE0, _uint(0xB0, video.width), _uint(0xBA, video.height))),
                _el(0xAE, _uint(0xD7, 2), _uint(0x73C5, 2), _uint(0x83, 2), _uint(0x9C, 0), _el(0x86, b"A_PCM/INT/LIT"),
                    _el(0xE1, _el(0xB5, struct.pack(">d", rate)), _uint(0x9F, channels), _uint(0x6264, 16)))))

    def _write(self, *parts: bytes):
        for p in parts:
            self._file.write(p)
            self.bytes_written += len(p)

    def video(self, time_us: int, key: bool, data: bytes):
        self._block(1, time_us, key, data, key)

    def audio(self, time_us: int, pcm: bytes):
        self._block(2, time_us, True, pcm, False)

    def _block(self, track, time_us, key, data, new_cluster):
        tick = max(0, time_us // TICK_US)
        if self._cluster is None or new_cluster or abs(tick - self._cluster) > 20_000:
            self._write(_id(0x1F43B675), UNKNOWN_SIZE, _uint(0xE7, tick))
            self._cluster = tick
        self._write(b"\xa3", _size(len(data) + 4),
                    struct.pack(">BhB", 0x80 | track, tick - self._cluster, 0x80 if key else 0), data)

    def close(self):
        self._file.close()
