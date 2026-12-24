"""Keeps a connection to the iPhone app alive and reports what it sends."""
import json
import logging
import queue
import socket
import threading
import time
from collections import deque

from . import protocol, usbmux

log = logging.getLogger(__name__)
NO_SERVICE, NO_DEVICE, NO_APP, CONNECTED = "no-service", "no-device", "no-app", "connected"


def now_us() -> int:
    return time.perf_counter_ns() // 1000


class PhoneLink:
    """Set the on_* attributes before start(). They are called on a background thread."""

    def __init__(self, direct: tuple[str, int] | None = None):
        self.direct = direct  # connect here instead of over USB (simulated iPhone)
        self.state = None
        self.config: protocol.VideoConfig | None = None
        self.on_state = self.on_hello = self.on_error = self.on_config = self.on_focus = lambda *_: None
        self.on_video = self.on_audio = lambda *_: None
        self._closed = threading.Event()
        self._out: queue.SimpleQueue | None = None
        self._sock: socket.socket | None = None
        self._offset = 0
        self._clock = deque(maxlen=16)

    def start(self):
        threading.Thread(target=self._run, name="iPhone link", daemon=True).start()

    def close(self):
        self._closed.set()
        self._shutdown(self._sock)

    def send(self, message: dict):
        if out := self._out:
            out.put(protocol.pack_json(message))

    def request_keyframe(self):
        self.send({"type": "keyframe"})

    def to_phone_us(self, local_us: float) -> int:
        """Converts a laptop timestamp to the iPhone's clock."""
        return int(local_us) + self._offset

    @staticmethod
    def _shutdown(sock):
        try:
            if sock:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _set_state(self, state):
        if state != self.state:
            self.state = state
            self.on_state(state)

    def _run(self):
        while not self._closed.is_set():
            try:
                if sock := self._connect():
                    with sock:
                        self._session(sock)
            except OSError as e:
                log.info("Link: %s", e)
            except Exception:
                log.exception("Link failed")
            self._closed.wait(1)

    def _connect(self):
        if self.direct:
            try:
                return socket.create_connection(self.direct, timeout=5)
            except OSError:
                self._set_state(NO_APP)
                return None
        try:
            devices = usbmux.list_usb_devices()
        except OSError:
            self._set_state(NO_SERVICE)
            return None
        for device in devices:
            if sock := usbmux.connect(device, protocol.PORT):
                return sock
        self._set_state(NO_APP if devices else NO_DEVICE)
        return None

    def _session(self, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(5)  # pongs arrive every second, so silence means the link is dead
        self._sock = sock
        self._out = out = queue.SimpleQueue()
        self._clock.clear()
        done = threading.Event()

        def write():
            try:
                while (m := out.get()) is not None:
                    sock.sendall(m)
            except OSError:
                self._shutdown(sock)

        def ping():
            count = 0
            while not done.wait(0.05 if count < 8 else 1):
                count += 1
                self.send({"type": "ping", "id": now_us()})

        threads = [threading.Thread(target=t, daemon=True) for t in (write, ping)]
        for t in threads:
            t.start()
        try:
            with sock.makefile("rb", buffering=1 << 20) as stream:
                while not self._closed.is_set():
                    kind, payload = protocol.read(stream)
                    if kind == protocol.VIDEO:
                        self.on_video(protocol.parse_video(payload))
                    elif kind == protocol.AUDIO:
                        self.on_audio(protocol.parse_audio(payload))
                    elif kind == protocol.CONFIG:
                        self.config = protocol.parse_config(payload)
                        self.on_config(self.config)
                    elif kind == protocol.JSON:
                        self._handle(json.loads(payload))
        finally:
            done.set()
            self._out = self._sock = self.config = None
            out.put(None)
            self._shutdown(sock)
            for t in threads:
                t.join(2)
            self._set_state(NO_APP)

    def _handle(self, m: dict):
        if m["type"] == "pong":
            received, sent = now_us(), m["id"]
            self._clock.append((received - sent, m["t"] - (sent + received) // 2))
            # The fastest round trip has the least queueing, so it gives the best estimate.
            self._offset = min(self._clock)[1]
        elif m["type"] == "hello":
            self._set_state(CONNECTED)
            self.on_hello(m["name"], m["cameras"])
        elif m["type"] == "focus":
            self.on_focus(m["position"])
        elif m["type"] == "error":
            self.on_error(m["message"])
