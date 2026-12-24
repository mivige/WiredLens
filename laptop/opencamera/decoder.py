"""Decodes the live stream for the preview and the virtual webcam."""
import logging
import queue
import subprocess
import threading

from . import ffmpeg, protocol

log = logging.getLogger(__name__)
WIDTH, HEIGHT = 1920, 1080
FRAME_SIZE = WIDTH * HEIGHT * 3 // 2


class PreviewDecoder:
    """Outputs 1920x1080 NV12. It may drop frames to stay live; recording never goes through here.

    on_frame is called on the decoder thread, with a buffer that is reused afterwards."""

    def __init__(self, config: protocol.VideoConfig, on_frame, request_keyframe):
        self._sets = protocol.parameter_sets(config)
        self._on_frame = on_frame
        self._request_keyframe = request_keyframe
        self._input = queue.Queue(30)
        self._waiting = True
        self._closed = False
        self._process = ffmpeg.start([
            "-hwaccel", "d3d11va", "-threads", "1", "-probesize", "32", "-analyzeduration", "0",
            "-fpsprobesize", "0", "-flags", "low_delay", "-f", config.codec, "-i", "pipe:0",
            "-vf", f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=bilinear,"
                   f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,format=nv12",
            "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        for target in (self._write, self._read, self._log):
            threading.Thread(target=target, name="Preview", daemon=True).start()

    def push(self, f: protocol.VideoFrame):
        if self._closed or (self._waiting and not f.key):
            return
        data = protocol.to_annex_b(f.data)
        try:
            self._input.put_nowait(self._sets + data if f.key else data)
            self._waiting = False
        except queue.Full:  # fell behind: skip ahead to a fresh keyframe
            if not self._waiting:
                self._waiting = True
                self._request_keyframe()

    def _write(self):
        try:
            while (data := self._input.get()) is not None:
                view = memoryview(data)
                while view:
                    view = view[self._process.stdin.write(view):]
        except (OSError, ValueError):
            pass

    def _read(self):
        buffer = memoryview(bytearray(FRAME_SIZE))
        try:
            while not self._closed:
                filled = 0
                while filled < FRAME_SIZE:
                    n = self._process.stdout.readinto(buffer[filled:])
                    if not n:
                        return
                    filled += n
                if not self._closed:
                    self._on_frame(buffer)
        except (OSError, ValueError):
            pass

    def _log(self):
        for line in self._process.stderr:
            if not self._closed:
                log.warning("Preview: %s", line.decode(errors="replace").strip())

    def close(self):
        self._closed = True
        self._process.kill()
        try:
            self._input.put_nowait(None)
        except queue.Full:
            pass  # the writer ends on the broken pipe
        self._process.wait(5)
