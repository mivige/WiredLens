"""Records the iPhone's original stream (no re-encoding) plus one audio source to MP4."""
import threading
from collections import deque
from pathlib import Path

from . import ffmpeg
from .mkv import MkvWriter
from .protocol import AudioChunk, VideoConfig, VideoFrame


class Recorder:
    def __init__(self, config: VideoConfig, path: Path, on_failed=lambda e: None):
        self.path = Path(path)
        self._temp = self.path.with_suffix(".recording.mkv")
        self._config, self._on_failed = config, on_failed
        self._lock = threading.Lock()
        self._writer: MkvWriter | None = None
        self._format: tuple[int, int] | None = None
        self._early_video: list[VideoFrame] = []
        self._early_audio = deque(maxlen=500)
        self._origin = None
        self._last = 0
        self._stopped = False

    @property
    def seconds(self) -> float:
        return 0 if self._origin is None else (self._last - self._origin) / 1e6

    @property
    def bytes_written(self) -> int:
        return self._writer.bytes_written if self._writer else 0

    def push_video(self, f: VideoFrame):
        self._guard(self._video, f)

    def push_audio(self, a: AudioChunk):
        self._guard(self._audio, a)

    def _guard(self, action, item):
        error = None
        with self._lock:
            if self._stopped:
                return
            try:
                action(item)
            except OSError as e:  # for example, the disk is full
                self._stopped, error = True, e
        if error:
            self._on_failed(error)

    def _video(self, f):
        if self._origin is None:
            if not f.key:
                return
            self._origin = f.pts_us
        self._last = f.pts_us
        if self._writer:
            self._writer.video(f.pts_us - self._origin, f.key, f.data)
            return
        self._early_video.append(f)
        # The header needs the audio format. After a second without audio, use a silent track.
        if self._format or f.pts_us - self._origin > 1_000_000:
            self._open()

    def _audio(self, a):
        self._format = self._format or (a.rate, a.channels)
        if (a.rate, a.channels) != self._format:
            return
        if self._writer:
            self._write_audio(a)
            return
        self._early_audio.append(a)
        if self._origin is not None:
            self._open()

    def _open(self):
        self._format = self._format or (48000, 1)
        self._writer = MkvWriter(self._temp, self._config, *self._format)
        for f in self._early_video:
            self._writer.video(f.pts_us - self._origin, f.key, f.data)
        for a in self._early_audio:
            self._write_audio(a)
        self._early_video.clear()
        self._early_audio.clear()

    def _write_audio(self, a):
        time, pcm = a.pts_us - self._origin, a.pcm
        if time < 0:  # trim what was captured before the first video frame
            pcm = pcm[-time * a.rate // 1_000_000 * a.channels * 2:]
            time = 0
        if pcm:
            self._writer.audio(time, pcm)

    def stop(self) -> Path | None:
        """Finishes the file; None if no video arrived. If the MP4 step fails, the .mkv is kept."""
        with self._lock:
            if not self._stopped and not self._writer and self._early_video:
                self._open()
            self._stopped = True
            if not self._writer:
                return None
            try:
                self._writer.close()
            except OSError:
                pass  # disk full: everything up to the last flush is still usable
        try:
            tag = ["-tag:v", "hvc1"] if self._config.codec == "hevc" else []
            ffmpeg.run(["-i", str(self._temp), "-map", "0", "-c:v", "copy", *tag,
                        "-af", "aresample=async=1000:first_pts=0", "-c:a", "aac", "-b:a", "256k",
                        "-movflags", "+faststart", "-n", str(self.path)])
        except Exception as e:
            raise RuntimeError(f"Could not create the MP4. Your recording is safe in {self._temp}\n{e}") from e
        self._temp.unlink()
        return self.path
