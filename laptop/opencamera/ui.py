import os
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QSettings, QSignalBlocker, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QMainWindow, QProgressBar, QPushButton,
                               QSlider, QStackedWidget, QVBoxLayout, QWidget)

from . import link as links
from .decoder import HEIGHT, WIDTH, PreviewDecoder
from .mic import LaptopMic, list_mics
from .recorder import Recorder
from .virtualcam import BLACK, VirtualCamera

STATUS = {
    links.NO_SERVICE: ("Apple USB service not running", "Install or start “Apple Devices” or iTunes on this laptop."),
    links.NO_DEVICE: ("Connect your iPhone", "Plug it in with a USB-C cable, unlock it and tap Trust."),
    links.NO_APP: ("Open OpenCamera on your iPhone", "Keep the app open and the iPhone unlocked."),
    links.CONNECTED: ("Starting camera…", ""),
}
IPHONE_MIC = "iPhone microphone"
STYLE = """
* { font-family: 'Segoe UI Variable', 'Segoe UI'; font-size: 14px; color: #f2f0f4; }
QMainWindow, #root { background: #17161a; }
#side { background: #211f26; }
#stage { background: #0c0b0e; }
#heading { font-size: 20px; font-weight: 600; }
#hint, #section { color: #a9a4b3; }
#error { color: #ffb4a9; }
QComboBox, QPushButton { background: #302d38; border: 1px solid #45414f; border-radius: 6px; padding: 8px 12px; }
QComboBox:hover, QPushButton:hover { background: #3a3644; }
QComboBox:focus, QPushButton:focus { border-color: #8fb8ff; }
QComboBox QAbstractItemView { background: #302d38; selection-background-color: #4a4559; }
QPushButton:checked { background: #274b86; border-color: #8fb8ff; }
#record { background: #c9342c; border-color: #c9342c; font-weight: 600; min-width: 110px; }
#record:hover { background: #dc4239; }
QComboBox:disabled, QPushButton:disabled, #record:disabled { background: #26242c; border-color: #34313c; color: #77727f; }
QSlider::groove:horizontal { background: #45414f; height: 4px; border-radius: 2px; }
QSlider::handle:horizontal { background: #f2f0f4; width: 16px; margin: -6px 0; border-radius: 8px; }
QSlider::handle:horizontal:disabled { background: #77727f; }
QProgressBar { background: #302d38; border: 0; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #67d391; border-radius: 3px; }
"""


def quality_label(width, height, fps):
    return f"{ {2160: '4K', 1080: '1080p', 720: '720p'}.get(height, f'{width}×{height}') } · {fps} FPS"


def bitrate(width, height, fps, codec, detail):
    mbps = {2160: 45, 1080: 16}.get(height, 8) * (1.5 if fps > 30 else 1)
    return int(mbps * (0.65 if codec == "hevc" else 1) * (1.8 if detail == "high" else 1) * 1_000_000)


def canvas_to_picture(x, y, width, height):
    """Maps a point on the 1920x1080 canvas (0 to 1) into the picture inside it, or None on the black bars."""
    scale = min(WIDTH / width, HEIGHT / height)
    px = (x - 0.5) * WIDTH / (width * scale) + 0.5
    py = (y - 0.5) * HEIGHT / (height * scale) + 0.5
    return (px, py) if 0 <= px <= 1 and 0 <= py <= 1 else None


class MicCombo(QComboBox):
    opening = Signal()

    def showPopup(self):
        self.opening.emit()
        super().showPopup()


class MainWindow(QMainWindow):
    state_changed = Signal(str)
    hello = Signal(str, list)
    phone_error = Signal(str)
    config_changed = Signal(object)
    frame_ready = Signal(object)
    focus_changed = Signal(float)
    saved = Signal(object, str)
    record_failed = Signal(object, str)

    def __init__(self, link: links.PhoneLink, output: Path | None = None, settings: QSettings | None = None):
        super().__init__()
        self.link = link
        self.output = output or Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)) / "OpenCamera"
        self.settings = settings or QSettings("OpenCamera", "OpenCamera")
        self.cameras: list[dict] = []
        self.decoder = self.recorder = self.webcam = self.mic = None
        self.level = 0.0
        self.last_file: Path | None = None
        self._saving = self._closing = self._preview_busy = False
        self._requested = None
        self._switching = False  # asked for a new stream that has not arrived yet
        self._focus_camera = None  # the camera that the focus controls describe
        self._marker = None  # (x, y, until): where to draw the focus square, on the canvas
        self._build()

        self.state_changed.connect(self._on_state)
        self.hello.connect(self._on_hello)
        self.phone_error.connect(self._on_phone_error)
        self.config_changed.connect(self._on_config)
        self.frame_ready.connect(self._show_frame)
        self.focus_changed.connect(self._on_focus)
        self.saved.connect(self._on_saved)
        self.record_failed.connect(self._on_record_failed)
        link.on_state, link.on_hello = self.state_changed.emit, self.hello.emit
        link.on_error, link.on_config = self.phone_error.emit, self.config_changed.emit
        link.on_focus = self.focus_changed.emit
        link.on_video, link.on_audio = self._video, self._phone_audio
        self.timer = QTimer(self, interval=66, timeout=self._tick)
        self.timer.start()
        self._on_state(links.NO_DEVICE)
        self._change_mic()
        link.start()

    # ---- layout

    def _build(self):
        self.setWindowTitle("OpenCamera")
        self.setStyleSheet(STYLE)
        self.setMinimumSize(900, 700)
        self.resize(1280, 760)

        self.device = QLabel("No iPhone", objectName="heading", wordWrap=True)
        self.camera, self.quality, self.detail = QComboBox(), QComboBox(), QComboBox()
        self.codec, self.rotation, self.mic_box = QComboBox(), QComboBox(), MicCombo()
        for box, items in ((self.detail, [("High", "high"), ("Standard (smaller files)", "standard")]),
                           (self.codec, [("H.264 (most compatible)", "h264"), ("HEVC (smaller files)", "hevc")]),
                           (self.rotation, [("Landscape", 0), ("Landscape, flipped", 180), ("Portrait", 90)])):
            for text, data in items:
                box.addItem(text, data)
        for key, box in (("detail", self.detail), ("codec", self.codec), ("rotation", self.rotation)):
            self._restore(box, key)
            box.activated.connect(self._apply)
        self.camera.activated.connect(self._change_camera)
        self.quality.activated.connect(self._apply)
        self.focus = QComboBox()
        self.focus.addItem("Automatic", "auto")
        self.focus.addItem("Manual", "manual")
        self.focus.activated.connect(self._change_focus)
        self.lens = QSlider(Qt.Orientation.Horizontal, maximum=1000, accessibleName="Focus distance, near to far")
        self.lens.setToolTip("Near ← → Far")
        self.lens.valueChanged.connect(self._move_lens)
        self._fill_mics()
        self.mic_box.opening.connect(self._refresh_mics)
        self.mic_box.activated.connect(self._change_mic)
        self.meter = QProgressBar(textVisible=False, maximum=100, accessibleName="Microphone level")

        side = QFrame(objectName="side", fixedWidth=280)
        column = QVBoxLayout(side)
        column.setContentsMargins(16, 16, 16, 16)
        column.setSpacing(6)
        column.addWidget(self.device)
        for text, box in (("Camera", self.camera), ("Quality", self.quality), ("Detail", self.detail),
                          ("Format", self.codec), ("Orientation", self.rotation), ("Focus", self.focus),
                          ("Microphone", self.mic_box)):
            column.addSpacing(8)
            label = QLabel(text, objectName="section")
            label.setBuddy(box)
            column.addWidget(label)
            box.setAccessibleName(text)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            column.addWidget(box)
            if box is self.focus:
                column.addWidget(self.lens)
        column.addWidget(self.meter)
        column.addStretch()
        self.folder = QPushButton("Open recordings folder", clicked=self._open_folder)
        column.addWidget(self.folder)

        self.record = QPushButton("Record", objectName="record", clicked=self.toggle_recording)
        self.webcam_button = QPushButton("Use as webcam", checkable=True, clicked=self._toggle_webcam)
        self.webcam_button.setToolTip("Then choose “OBS Virtual Camera” in Zoom, Teams, Meet and other apps")
        self.message = QLabel(objectName="hint", wordWrap=True)
        bar = QHBoxLayout()
        bar.setContentsMargins(16, 10, 16, 10)
        bar.setSpacing(10)
        bar.addWidget(self.message, 1)
        bar.addWidget(self.webcam_button)
        bar.addWidget(self.record)

        self.heading = QLabel(objectName="heading", alignment=Qt.AlignmentFlag.AlignCenter)
        self.hint = QLabel(objectName="hint", alignment=Qt.AlignmentFlag.AlignCenter)
        waiting = QWidget(objectName="stage")
        middle = QVBoxLayout(waiting)
        middle.addStretch()
        middle.addWidget(self.heading)
        middle.addWidget(self.hint)
        middle.addStretch()
        self.video = QVideoWidget()
        self.video.setCursor(Qt.CursorShape.CrossCursor)
        QApplication.instance().installEventFilter(self)  # the video is a native window with its own events
        self.stage = QStackedWidget(objectName="stage")
        self.stage.addWidget(waiting)
        self.stage.addWidget(self.video)

        main = QVBoxLayout()
        main.setSpacing(0)
        main.addLayout(bar)
        main.addWidget(self.stage, 1)
        root = QWidget(objectName="root")
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(side)
        row.addLayout(main, 1)
        self.setCentralWidget(root)

    def _restore(self, box, key):
        saved = self.settings.value(key)
        index = next((i for i in range(box.count()) if str(box.itemData(i)) == str(saved)), 0)
        box.setCurrentIndex(index)

    def _say(self, text, error=False):
        self.message.setObjectName("error" if error else "hint")
        self.message.style().polish(self.message)
        self.message.setText(text)

    def _show_error(self, text):
        self._say(text, True)

    def _on_phone_error(self, text):
        self._requested = None  # allow choosing the same settings again
        self._show_error(text)

    def _update_controls(self):
        live = self.decoder is not None
        recording = self.recorder is not None
        for box in (self.camera, self.quality, self.detail, self.codec, self.rotation):
            box.setEnabled(self.link.state == links.CONNECTED and not recording)
        self.mic_box.setEnabled(not recording)
        # Focus can change while recording.
        can_focus = live and not self._switching and self._camera().get("manualFocus", False)
        self.focus.setEnabled(can_focus)
        self.lens.setEnabled(can_focus and self.focus.currentData() == "manual")
        self.record.setEnabled(recording or (live and not self._saving and not self._switching))
        self.record.setText("Saving…" if self._saving else "Stop" if recording else "Record")

    # ---- focus

    def _camera(self) -> dict:
        index = self.camera.currentIndex()
        return self.cameras[index] if 0 <= index < len(self.cameras) else {}

    def _change_focus(self):
        # Without a position the iPhone holds the current focus and reports it back for the slider.
        self.link.send({"type": "focus", "mode": self.focus.currentData()})
        self._update_controls()

    def _move_lens(self, value):
        self.link.send({"type": "focus", "mode": "manual", "position": value / 1000})

    def _on_focus(self, position):
        if self.focus.currentData() == "manual" and not self.lens.isSliderDown():
            with QSignalBlocker(self.lens):
                self.lens.setValue(round(position * 1000))

    def _restore_focus(self):
        """A new stream starts in automatic. Keep a manual focus if the camera is still the same."""
        if self._focus_camera != self.camera.currentData():
            self._focus_camera = self.camera.currentData()
            self.focus.setCurrentIndex(0)
        elif self.focus.currentData() == "manual":
            self._move_lens(self.lens.value())

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.MouseButtonPress and watched.isWindowType()
                and event.button() == Qt.MouseButton.LeftButton and self.video.isVisible()
                and QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None):
            p = self.video.mapFromGlobal(event.globalPosition())
            scale = min(self.video.width() / WIDTH, self.video.height() / HEIGHT)
            self._focus_at((p.x() - self.video.width() / 2) / (WIDTH * scale) + 0.5,
                           (p.y() - self.video.height() / 2) / (HEIGHT * scale) + 0.5)
        return super().eventFilter(watched, event)

    def _focus_at(self, x, y):
        config = self.link.config
        if not config or self._switching or not self._camera().get("focusPoint"):
            return
        if point := canvas_to_picture(x, y, config.width, config.height):
            self.link.send({"type": "focus", "mode": "point", "x": point[0], "y": point[1]})
            self._marker = (int(x * WIDTH), int(y * HEIGHT), time.monotonic() + 1)
            self.focus.setCurrentIndex(self.focus.findData("manual"))
            self._update_controls()

    def _draw_marker(self, luma):
        if not self._marker or time.monotonic() > self._marker[2]:
            return
        x = min(max(self._marker[0], 60), WIDTH - 60)
        y = min(max(self._marker[1], 60), HEIGHT - 60)
        # White with a dark outline, to show on any picture.
        for size, line, shade in ((60, 10, 16), (57, 4, 235)):
            for a in (-size, size - line):
                luma[y - size:y + size, x + a:x + a + line] = shade
                luma[y + a:y + a + line, x - size:x + size] = shade

    # ---- iPhone

    def _on_state(self, state):
        heading, hint = STATUS[state]
        self.heading.setText(heading)
        self.hint.setText(hint)
        if state != links.CONNECTED:
            self.device.setText("No iPhone")
            self._requested = None
            if self.recorder:
                self._say("The iPhone disconnected. Saving what was recorded…", True)
                self._stop_recording()
            self._close_decoder()
            if self.webcam:
                self.webcam.write(BLACK)
        self._update_controls()

    def _on_hello(self, name, cameras):
        self.device.setText(name)
        self.cameras = cameras
        self.camera.clear()
        for c in cameras:
            self.camera.addItem(c["name"], c["id"])
        self._restore(self.camera, "camera")
        self._change_camera()
        self._update_controls()

    def _change_camera(self):
        self.quality.clear()
        if not self.cameras:
            return
        formats = self.cameras[self.camera.currentIndex()]["formats"]
        for f in sorted(formats, key=lambda f: -f["height"]):
            for fps in sorted(f["fps"], reverse=True):
                self.quality.addItem(quality_label(f["width"], f["height"], fps), f"{f['width']}x{f['height']}x{fps}")
        saved = self.settings.value("quality", "1920x1080x30")
        self.quality.setCurrentIndex(max(0, self.quality.findData(saved)))
        self._apply()

    def _apply(self):
        for key, box in (("camera", self.camera), ("quality", self.quality), ("detail", self.detail),
                         ("codec", self.codec), ("rotation", self.rotation)):
            if box.currentData() is not None:
                self.settings.setValue(key, box.currentData())
        if self.link.state != links.CONNECTED or self.quality.currentData() is None or self.recorder:
            return
        w, h, fps = map(int, self.quality.currentData().split("x"))
        codec = self.codec.currentData()
        request = {"type": "start", "camera": self.camera.currentData(), "width": w, "height": h, "fps": fps,
                   "codec": codec, "bitrate": bitrate(w, h, fps, codec, self.detail.currentData()),
                   "rotation": self.rotation.currentData()}
        if request != self._requested:
            self._requested = request
            self._switching = True
            self._say("")
            self.link.send(request)
            self._update_controls()

    def _on_config(self, config):
        if self.link.config is not config:
            return  # already replaced, or the iPhone is gone
        self._switching = False
        if self.recorder:
            # The stream changed format, which one file cannot hold.
            self._say("The iPhone changed its video format. Saving what was recorded…", True)
            self._stop_recording()
        self._close_decoder()
        try:
            self.decoder = PreviewDecoder(config, self._decoded, self.link.request_keyframe)
        except (RuntimeError, OSError) as e:
            self._show_error(str(e))
        self.link.request_keyframe()
        self._restore_focus()
        self._update_controls()

    def _close_decoder(self):
        decoder, self.decoder = self.decoder, None
        if decoder:
            decoder.close()
        self.stage.setCurrentIndex(0)

    # ---- called on background threads

    def _video(self, frame):
        if recorder := self.recorder:
            recorder.push_video(frame)
        if decoder := self.decoder:
            decoder.push(frame)

    def _phone_audio(self, chunk):
        if self.mic is None:
            self._audio(chunk)

    def _audio(self, chunk):
        if recorder := self.recorder:
            recorder.push_audio(chunk)
        samples = np.frombuffer(chunk.pcm, "<i2")
        if samples.size:
            self.level = max(self.level, float(np.abs(samples.astype(np.int32)).max()) / 32768)

    def _decoded(self, nv12):
        if webcam := self.webcam:
            webcam.write(nv12)
        if not self._preview_busy and not self.isMinimized():
            self._preview_busy = True
            self.frame_ready.emit(bytes(nv12))

    # ---- preview

    def _show_frame(self, nv12):
        self._preview_busy = False
        if not self.decoder:
            return
        fmt = QVideoFrameFormat(QSize(WIDTH, HEIGHT), QVideoFrameFormat.PixelFormat.Format_NV12)
        fmt.setColorSpace(QVideoFrameFormat.ColorSpace.ColorSpace_BT709)
        fmt.setColorRange(QVideoFrameFormat.ColorRange.ColorRange_Video)
        frame = QVideoFrame(fmt)
        if not frame.map(QVideoFrame.MapMode.WriteOnly):
            return
        source = np.frombuffer(nv12, np.uint8).reshape(-1, WIDTH)
        for plane, rows in ((0, source[:HEIGHT]), (1, source[HEIGHT:])):
            stride = frame.bytesPerLine(plane)
            target = np.frombuffer(frame.bits(plane), np.uint8)[:stride * len(rows)].reshape(len(rows), stride)
            target[:, :WIDTH] = rows
            if plane == 0:
                self._draw_marker(target)
        frame.unmap()
        self.video.videoSink().setVideoFrame(frame)
        self.stage.setCurrentIndex(1)

    def _tick(self):
        self.meter.setValue(int(min(1, self.level) ** 0.5 * 100))
        self.level *= 0.7
        if self.recorder:
            s = int(self.recorder.seconds)
            self._say(f"Recording  {s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}  ·  {self.recorder.bytes_written / 1e6:,.0f} MB")

    # ---- microphone

    def _fill_mics(self, refresh=False):
        chosen = self.mic_box.currentText() or self.settings.value("mic", IPHONE_MIC)
        self.mic_box.clear()
        self.mic_box.addItem(IPHONE_MIC)
        try:
            self.mic_box.addItems(list_mics(refresh))
        except Exception as e:
            self._mic_error = str(e)
        self.mic_box.setCurrentIndex(max(0, self.mic_box.findText(chosen)))

    def _refresh_mics(self):
        if self.mic is None:
            self._fill_mics(refresh=True)

    def _change_mic(self):
        if self.mic:
            self.mic.close()
            self.mic = None
        name = self.mic_box.currentText()
        if name != IPHONE_MIC:
            try:
                self.mic = LaptopMic(name, self.link, self._audio)
            except Exception as e:
                self.mic_box.setCurrentIndex(0)
                self._show_error(f"Could not open {name}, using the iPhone microphone. {e}")
                return
        self.settings.setValue("mic", name)

    # ---- webcam and recording

    def _toggle_webcam(self):
        if self.webcam:
            webcam, self.webcam = self.webcam, None
            webcam.close()
            self._say("")
        else:
            try:
                fps = int((self.quality.currentData() or "0x0x30").split("x")[2])
                self.webcam = VirtualCamera(fps)
                self._say("Webcam on. Choose “OBS Virtual Camera” in your video app.")
            except (RuntimeError, OSError) as e:
                self._show_error(str(e))
        self.webcam_button.setChecked(self.webcam is not None)

    def toggle_recording(self):
        if self.recorder:
            self._stop_recording()
            return
        config = self.link.config
        if not config or self._saving or self._switching:
            return
        try:
            self.output.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._show_error(str(e))
            return
        path = self.output / f"OpenCamera {datetime.now():%Y-%m-%d %H.%M.%S}.mp4"
        recorder = Recorder(config, path, lambda e: self.record_failed.emit(recorder, str(e)))
        self.recorder = recorder
        self.link.send({"type": "recording", "active": True})  # the iPhone turns its screen black
        self.link.request_keyframe()
        self._update_controls()

    def _on_record_failed(self, recorder, error):
        if self.recorder is recorder:
            self._stop_recording()
            self._show_error(f"Recording stopped: {error}")

    def _stop_recording(self):
        recorder, self.recorder = self.recorder, None
        self.link.send({"type": "recording", "active": False})
        self._saving = True
        self._update_controls()

        def finish():
            try:
                self.saved.emit(recorder.stop(), "")
            except Exception as e:
                self.saved.emit(None, str(e))
        # Not a daemon: Python waits for it, so quitting cannot cut the file short.
        threading.Thread(target=finish, name="Save recording").start()

    def _on_saved(self, path, error):
        self._saving = False
        self._update_controls()
        if path:
            self.last_file = path
            self._say(f"Saved {path.name}")
        else:
            self._show_error(error or "Nothing was recorded: no video arrived.")
        if self._closing:
            self.close()

    def _open_folder(self):
        self.output.mkdir(parents=True, exist_ok=True)
        os.startfile(self.output)

    def closeEvent(self, event):
        if self.recorder:
            self._stop_recording()
        if self._saving:  # close once the file is finished
            self._closing = True
            self._say("Saving the recording before closing…")
            event.ignore()
            return
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)
        self.link.send({"type": "stop"})
        self.link.close()
        self._close_decoder()
        if self.mic:
            self.mic.close()
        if self.webcam:
            self.webcam.close()
            self.webcam = None
        event.accept()
