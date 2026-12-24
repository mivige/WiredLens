"""Messages exchanged with the iPhone app. See docs/PROTOCOL.md."""
import json
import struct
from dataclasses import dataclass

PORT = 7799
JSON, CONFIG, VIDEO, AUDIO = 1, 2, 3, 4
MAX_MESSAGE = 64 << 20
START_CODE = b"\0\0\0\1"


@dataclass(frozen=True)
class VideoConfig:
    codec: str  # "h264" or "hevc"
    width: int
    height: int
    record: bytes  # avcC or hvcC


@dataclass(frozen=True)
class VideoFrame:
    pts_us: int
    key: bool
    data: bytes  # NAL units with 4-byte length prefixes


@dataclass(frozen=True)
class AudioChunk:
    pts_us: int
    rate: int
    channels: int
    pcm: bytes  # s16le


def pack(kind: int, payload: bytes) -> bytes:
    return struct.pack(">IB", len(payload) + 1, kind) + payload


def pack_json(message: dict) -> bytes:
    return pack(JSON, json.dumps(message).encode())


def read(stream) -> tuple[int, bytes]:
    header = stream.read(5)
    if len(header) < 5:
        raise ConnectionError("Connection closed")
    length, kind = struct.unpack(">IB", header)
    if not 1 <= length <= MAX_MESSAGE:
        raise ConnectionError("Bad message length")
    payload = stream.read(length - 1)
    if len(payload) < length - 1:
        raise ConnectionError("Connection closed")
    return kind, payload


def parse_config(p: bytes) -> VideoConfig:
    codec, w, h = struct.unpack_from(">BHH", p)
    return VideoConfig({1: "h264", 2: "hevc"}[codec], w, h, p[5:])


def parse_video(p: bytes) -> VideoFrame:
    pts, flags = struct.unpack_from(">qB", p)
    return VideoFrame(pts, bool(flags & 1), p[9:])


def parse_audio(p: bytes) -> AudioChunk:
    pts, rate, channels = struct.unpack_from(">qIB", p)
    if not rate or not channels:
        raise ConnectionError("Bad audio format")
    return AudioChunk(pts, rate, channels, p[13:])


def to_annex_b(data: bytes) -> bytes:
    """Replaces 4-byte length prefixes with start codes, for raw H.264/HEVC decoders."""
    out = bytearray(data)
    i = 0
    while i + 4 <= len(out):
        n = int.from_bytes(out[i:i + 4], "big")
        out[i:i + 4] = START_CODE
        i += 4 + n
    return bytes(out)


def parameter_sets(c: VideoConfig) -> bytes:
    """The parameter sets of an avcC or hvcC record, as Annex B."""
    r, out = c.record, bytearray()

    def copy(p: int, count: int) -> int:
        for _ in range(count):
            n = int.from_bytes(r[p:p + 2], "big")
            out.extend(START_CODE + r[p + 2:p + 2 + n])
            p += 2 + n
        return p

    if c.codec == "h264":
        p = copy(6, r[5] & 0x1F)
        copy(p + 1, r[p])
    else:
        p = 23
        for _ in range(r[22]):
            p = copy(p + 3, int.from_bytes(r[p + 1:p + 3], "big"))
    return bytes(out)
