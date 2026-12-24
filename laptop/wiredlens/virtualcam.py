"""Feeds the "OBS Virtual Camera" driver through its shared memory queue.

The layout is that of shared-memory-queue.c in OBS Studio. OBS itself need not run."""
import ctypes
import mmap
import struct
import threading
import time
import winreg

from .decoder import FRAME_SIZE, HEIGHT, WIDTH

NAME = "OBSVirtualCamVideo"
CLSID = r"CLSID\{A3FCE0F5-3493-419F-958A-ABA1250EC20B}"
HEADER, FRAME_HEADER = 96, 32
SLOT = (FRAME_SIZE + FRAME_HEADER + 31) & ~31
STARTING, READY, STOPPING = 1, 2, 3
BLACK = b"\x10" * (WIDTH * HEIGHT) + b"\x80" * (WIDTH * HEIGHT // 2)

_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.OpenFileMappingW.restype = ctypes.c_void_p
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def is_installed() -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, CLSID))
        return True
    except OSError:
        return False


class VirtualCamera:
    def __init__(self, fps: int):
        if not is_installed():
            raise RuntimeError("The OBS Virtual Camera driver is missing. Install OBS Studio to add it.")
        if handle := _kernel32.OpenFileMappingW(4, False, NAME):
            _kernel32.CloseHandle(handle)
            raise RuntimeError("The virtual webcam is busy. Stop it in OBS, or close apps that are using it, and try again.")
        self._lock = threading.Lock()
        self._map = mmap.mmap(-1, HEADER + 3 * SLOT, tagname=NAME)
        self._index = 0
        offsets = [HEADER + i * SLOT for i in range(3)]
        struct.pack_into("<9I4xQ", self._map, 0, 0, 0, STARTING, *offsets, 0, WIDTH, HEIGHT, 10_000_000 // fps)
        self.write(BLACK)

    def write(self, nv12):
        with self._lock:
            if self._map is None:
                return
            self._index += 1
            struct.pack_into("<I", self._map, 0, self._index)
            at = HEADER + self._index % 3 * SLOT
            struct.pack_into("<Q", self._map, at, time.perf_counter_ns())
            self._map[at + FRAME_HEADER:at + FRAME_HEADER + FRAME_SIZE] = nv12
            struct.pack_into("<II", self._map, 4, self._index, READY)

    def close(self):
        with self._lock:
            if self._map is not None:
                struct.pack_into("<I", self._map, 8, STOPPING)
                self._map.close()
                self._map = None
