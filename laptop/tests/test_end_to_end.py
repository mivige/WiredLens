import re
import subprocess
import threading
import time

import pytest
from fake_phone import CLOCK_SKEW_US, FakePhone, make_clip

from opencamera import usbmux, virtualcam
from opencamera.decoder import PreviewDecoder
from opencamera.link import CONNECTED, PhoneLink, now_us
from opencamera.mic import LaptopMic, list_mics
from opencamera.recorder import Recorder


def run(*args):
    p = subprocess.run(args, capture_output=True, timeout=60)
    return (p.stdout + p.stderr).decode(errors="replace")


def numbers(pattern, text):
    return [float(x) for x in re.findall(pattern, text)]


@pytest.fixture
def phone():
    p = FakePhone()
    yield p
    p.close()


@pytest.fixture
def link(phone):
    link = PhoneLink(("127.0.0.1", phone.port))
    yield link
    link.close()


def stream(link, w, h, fps, codec):
    make_clip(w, h, fps, codec)
    hello, config = threading.Event(), threading.Event()
    link.on_hello = lambda *_: hello.set()
    link.on_config = lambda _: config.set()
    link.start()
    assert hello.wait(10)
    link.send({"type": "start", "camera": "wide", "width": w, "height": h, "fps": fps,
               "codec": codec, "bitrate": 20_000_000, "rotation": 0})
    assert config.wait(10)


@pytest.mark.parametrize("w,h,fps,codec", [(1920, 1080, 60, "h264"), (1280, 720, 30, "hevc"), (3840, 2160, 30, "hevc")])
def test_records_every_frame_in_sync(link, tmp_path, w, h, fps, codec):
    stream(link, w, h, fps, codec)
    recorder = Recorder(link.config, tmp_path / "out.mp4")
    link.on_video, link.on_audio = recorder.push_video, recorder.push_audio
    time.sleep(5)
    path = recorder.stop()
    assert [p.name for p in tmp_path.iterdir()] == ["out.mp4"]

    info = run("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0", str(path))
    assert f"{codec},{w},{h}" in info and "aac" in info
    times = numbers(r"([\d.]+)", run("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                     "packet=pts_time", "-of", "csv=p=0", str(path)))
    assert fps * 3 < len(times) < fps * 6
    assert all(0.5 / fps < b - a < 1.5 / fps for a, b in zip(times, times[1:]))

    # Each white flash must start together with its beep.
    log = run("ffmpeg", "-hide_banner", "-i", str(path), "-vf", "scale=320:-2,negate,blackdetect=d=0.03:pic_th=0.95",
              "-af", "silencedetect=n=-35dB:d=0.3", "-f", "null", "-")
    flashes = [t for t in numbers(r"black_start:([\d.]+)", log) if t > 0.5]
    beeps = [t for t in numbers(r"silence_end: ([\d.]+)", log) if t > 0.5]
    assert len(flashes) >= 2 and len(beeps) >= 2, log
    worst = max(min(abs(f - b) for b in beeps) for f in flashes if f < beeps[-1] + 0.1)
    print(f"worst A/V offset {worst * 1000:.0f} ms")
    assert worst < 0.04


def test_clock_sync(link):
    stream(link, 1280, 720, 30, "h264")
    time.sleep(1)
    assert abs(link.to_phone_us(0) - CLOCK_SKEW_US) < 5000


def test_unplugging_keeps_the_recording(phone, link, tmp_path):
    stream(link, 1280, 720, 30, "h264")
    recorder = Recorder(link.config, tmp_path / "cut.mp4")
    lost = threading.Event()
    link.on_state = lambda s: s != CONNECTED and lost.set()
    link.on_video, link.on_audio = recorder.push_video, recorder.push_audio
    time.sleep(2.5)
    phone.drop()
    assert lost.wait(10)
    seconds = numbers(r"([\d.]+)", run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                       str(recorder.stop())))[0]
    assert seconds > 1


def test_laptop_microphone(link):
    """Checks timing only; no audio is stored."""
    mics = [m for m in list_mics() if "Camo" not in m]
    if not mics:
        pytest.skip("No microphone")
    stream(link, 1280, 720, 30, "h264")
    chunks = []
    mic = LaptopMic(mics[0], link, lambda c: chunks.append((c.pts_us, len(c.pcm) / 2 / c.channels / c.rate)))
    time.sleep(2)
    mic.close()
    assert sum(d for _, d in chunks) > 1.5
    assert abs(chunks[-1][0] - (now_us() + CLOCK_SKEW_US)) < 400_000
    gaps = [b[0] - a[0] - a[1] * 1e6 for a, b in zip(chunks, chunks[1:])]
    assert max(map(abs, gaps)) < 20_000


def test_usbmux_service_answers():
    assert isinstance(usbmux.list_usb_devices(), list)


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_live_preview_and_webcam(link, codec):
    """Measures live speed, so run it without other load."""
    stream(link, 3840, 2160, 30, codec)
    pushed, shown = [], []
    camera = virtualcam.VirtualCamera(30)

    def show(frame):
        shown.append(time.perf_counter())
        camera.write(frame)
    decoder = PreviewDecoder(link.config, show, link.request_keyframe)

    def push(frame):
        if pushed or frame.key:
            pushed.append(time.perf_counter())
        decoder.push(frame)
    try:
        link.on_video = push
        time.sleep(3)
        before = len(shown)
        time.sleep(3)
        rate = (len(shown) - before) / 3
        delays = sorted(s - p for p, s in list(zip(pushed, shown))[before:])
        print(f"{codec}: {rate:.0f} fps, median delay {delays[len(delays) // 2] * 1000:.0f} ms")
        assert 25 < rate < 35
        assert delays[len(delays) // 2] < 0.25

        # Read it back the way a video-call app would. The test pattern is colourful; the placeholder is not.
        log = run("ffmpeg", "-hide_banner", "-f", "dshow", "-video_size", "1920x1080", "-i", "video=OBS Virtual Camera",
                  "-frames:v", "30", "-vf", "signalstats,metadata=print:key=lavfi.signalstats.SATAVG", "-f", "null", "-")
        saturation = numbers(r"SATAVG=([\d.]+)", log)
        assert len(saturation) >= 25, log
        assert max(saturation) > 40
    finally:
        decoder.close()
        camera.close()
