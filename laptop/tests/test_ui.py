"""Drives the real window against the simulated iPhone."""
import os
import time

import pytest
from fake_phone import FakePhone, make_clip
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

from opencamera.link import PhoneLink
from opencamera.ui import MainWindow


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    return app


def wait(app, condition, seconds=15):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "Timed out"
        app.processEvents()
        time.sleep(0.005)


def pause(app, seconds):
    end = time.monotonic() + seconds
    wait(app, lambda: time.monotonic() > end, seconds + 1)


def choose(box, data):
    index = box.findData(data)
    assert index >= 0, data
    box.setCurrentIndex(index)
    box.activated.emit(index)


def screenshot(app, window, name):
    if folder := os.environ.get("OPENCAMERA_SCREENSHOTS"):
        # Grab the screen area: grabbing the window itself misses GPU-drawn video.
        window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        window.show()
        pause(app, 0.5)
        corner = window.mapToGlobal(window.rect().topLeft()) - window.screen().geometry().topLeft()
        window.screen().grabWindow(0, corner.x(), corner.y(), window.width(), window.height()).save(f"{folder}/{name}.png")


def test_record_switch_and_unplug(app, tmp_path):
    make_clip(1920, 1080, 30, "h264")
    make_clip(1280, 720, 60, "h264")
    phone = FakePhone()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(PhoneLink(("127.0.0.1", phone.port)), tmp_path / "videos", settings)
    window.show()
    try:
        screenshot(app, window, "waiting")
        live = lambda: window.stage.currentIndex() == 1
        wait(app, live)
        assert [window.camera.itemText(i) for i in range(3)] == ["Back Camera", "Back Ultra Wide Camera", "Front Camera"]
        assert window.quality.currentText() == "1080p · 30 FPS"
        assert window.quality.itemText(0) == "4K · 30 FPS"

        choose(window.camera, "front")
        choose(window.quality, "1280x720x60")
        assert not window.record.isEnabled()  # until the new stream arrives
        wait(app, lambda: window.record.isEnabled() and live())
        assert window.link.config.height == 720
        assert phone.requests[-1]["camera"] == "front" and phone.requests[-1]["fps"] == 60

        window.record.click()
        pause(app, 2.5)
        assert window.record.text() == "Stop" and not window.camera.isEnabled()
        assert window.meter.value() > 0
        assert phone.recording == [True]
        screenshot(app, window, "recording")
        window.record.click()
        wait(app, lambda: window.last_file is not None)
        assert window.last_file.stat().st_size > 100_000
        assert window.record.isEnabled()
        assert phone.recording == [True, False]

        first = window.last_file
        window.record.click()
        pause(app, 1.5)
        phone.drop()
        wait(app, lambda: window.last_file != first)
        assert window.last_file.exists() and not live()
        assert not window.record.isEnabled()

        window._on_state("connected")  # settings survive a restart
        assert settings.value("camera") == "front"
    finally:
        window.close()
        phone.close()
