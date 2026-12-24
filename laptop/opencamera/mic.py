"""Laptop microphones, stamped on the iPhone's clock."""
import sounddevice as sd

from .link import PhoneLink, now_us
from .protocol import AudioChunk


def list_mics(refresh=False) -> list[str]:
    """Names of the WASAPI inputs. Only refresh while no microphone is open."""
    if refresh:  # PortAudio reads the device list once, when it initialises
        sd._terminate()
        sd._initialize()
    return [d["name"] for d in sd.query_devices() if d["max_input_channels"] and _is_wasapi(d)]


def _is_wasapi(device) -> bool:
    return sd.query_hostapis(device["hostapi"])["name"] == "Windows WASAPI"


class LaptopMic:
    def __init__(self, name: str, link: PhoneLink, on_chunk):
        index, info = next(((i, d) for i, d in enumerate(sd.query_devices())
                            if d["name"] == name and d["max_input_channels"] and _is_wasapi(d)), (None, None))
        if info is None:
            raise RuntimeError(f"Microphone not found: {name}")
        self._link, self._on_chunk = link, on_chunk
        self._rate = int(info["default_samplerate"])
        self._next = None
        self._stream = sd.RawInputStream(device=index, samplerate=self._rate, dtype="int16", latency="low",
                                         channels=info["max_input_channels"], callback=self._callback)
        self._channels = self._stream.channels
        self._stream.start()

    def _callback(self, data, frames, _time, _status):
        # Count samples for a steady timeline, and lean gently towards the arrival time
        # so that clock drift cannot build up over a long recording.
        duration = frames * 1e6 / self._rate
        arrival = now_us() - duration
        if self._next is None or abs(arrival - self._next) > 100_000:
            self._next = arrival
        else:
            self._next += (arrival - self._next) * 0.01
        self._on_chunk(AudioChunk(self._link.to_phone_us(self._next), self._rate, self._channels, bytes(data)))
        self._next += duration

    def close(self):
        self._stream.close()
