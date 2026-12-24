"""Drives the real window against the simulated iPhone."""
import os
import time

import pytest
from fake_phone import FakePhone, make_clip
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from wiredlens.link import PhoneLink
from wiredlens.ui import MainWindow, canvas_to_picture


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    return app


def wait(app, condition, seconds=15, detail=lambda: ""):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, f"Timed out. {detail()}"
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
    if folder := os.environ.get("WIREDLENS_SCREENSHOTS"):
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
        assert [window.camera.itemText(i) for i in range(4)] == ["Back Camera", "Back Camera 2x", "Back Ultra Wide Camera", "Front Camera"]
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
        wait(app, lambda: window.last_file is not None, detail=lambda: f"{window.record.text()}: {window.message.text()}")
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


def test_canvas_to_picture():
    assert canvas_to_picture(0.25, 0.75, 3840, 2160) == pytest.approx((0.25, 0.75))
    assert canvas_to_picture(0.5, 0.25, 1080, 1920) == pytest.approx((0.5, 0.25))
    assert canvas_to_picture(0.1, 0.5, 1080, 1920) is None  # black bar beside a portrait picture


def test_focus(app, tmp_path):
    for size in ((1920, 1080), (1280, 720)):
        make_clip(*size, 30, "h264")
    phone = FakePhone()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(PhoneLink(("127.0.0.1", phone.port)), tmp_path / "videos", settings)
    window.show()
    ready = lambda: window.record.isEnabled() and window.stage.currentIndex() == 1
    try:
        wait(app, ready)
        choose(window.camera, "wide@2x")
        wait(app, ready)
        assert phone.requests[-1]["camera"] == "wide@2x"
        assert window.focus.isEnabled() and not window.lens.isEnabled()

        # Click the native video window like a real mouse would, while recording.
        window.record.click()
        wait(app, lambda: window.recorder.seconds > 0, 0.5)  # starts at once, on a requested keyframe
        native = [w for w in app.allWindows() if "Video" in w.metaObject().className() and w.isVisible()]
        assert native, [w.metaObject().className() for w in app.allWindows()]
        QTest.mouseClick(native[0], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(native[0].width() // 4, native[0].height() // 2))
        wait(app, lambda: window.lens.value() == 700)
        assert [m["mode"] for m in phone.focus] == ["point"]
        assert phone.focus[0]["x"] == pytest.approx(0.25, abs=0.01) and phone.focus[0]["y"] == pytest.approx(0.5, abs=0.01)
        assert window.focus.currentData() == "manual" and window.lens.isEnabled()
        pause(app, 0.2)
        screenshot(app, window, "focus")
        window.lens.setValue(300)
        wait(app, lambda: phone.focus[-1].get("position") == 0.3)
        window.record.click()
        wait(app, lambda: window.last_file is not None, detail=lambda: f"{window.record.text()}: {window.message.text()}")

        choose(window.quality, "1280x720x30")  # same camera: the focus is kept
        count = len(phone.focus)
        wait(app, lambda: len(phone.focus) > count)
        assert phone.focus[-1]["position"] == 0.3
        wait(app, ready)
        choose(window.camera, "wide")  # another camera: back to automatic
        wait(app, ready)
        assert window.focus.currentData() == "auto"
        choose(window.camera, "ultra")  # cannot focus
        wait(app, ready)
        assert not window.focus.isEnabled()
    finally:
        window.close()
        phone.close()
