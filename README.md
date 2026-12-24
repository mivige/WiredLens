# WiredLens

Use an iPhone as a camera for a Windows laptop over USB: live preview, recording with audio, and a virtual webcam.

- `ios/`: iPhone app (Swift, iOS 17+). Captures, encodes in hardware and sends over the cable.
- `laptop/`: Windows app (Python). Previews, records and feeds the webcam.
- `docs/PROTOCOL.md`: what the two say to each other.

## Install the iPhone app (no Mac needed)

1. Download `WiredLens.ipa` from the [latest release](https://github.com/mivige/WiredLens/releases/latest).
   For development builds, open **Actions > iPhone app** and download **WiredLens-ipa** from a run instead.
2. Connect the iPhone and install the `.ipa` with [Sideloadly](https://sideloadly.io) and your Apple ID.
3. On the iPhone, turn on **Settings > Privacy & Security > Developer Mode**, then trust your Apple ID in
   **Settings > General > VPN & Device Management**.

With a free Apple ID the app stops opening after 7 days; install it again the same way.

## Use it

Needs Python 3.11+, FFmpeg (`winget install Gyan.FFmpeg`) and Apple's USB driver (Apple Devices or iTunes).

1. Double-click `laptop/WiredLens.cmd`. The first start downloads the libraries.
2. Connect the iPhone, open WiredLens on it and keep it open.
3. Choose camera, quality and microphone, then press **Record**. Files go to `Videos/WiredLens`.

**Focus:** automatic by default. Click the preview to focus on a point and hold it, or choose **Manual** and use the
slider. Both also work while recording. Choose **Automatic** to go back.

While recording, the iPhone screen goes black to save battery. Tap it to see the status for a few seconds.
Don't lock the iPhone: that stops the camera.

If the picture is upside down, choose **Landscape, flipped**.

**Webcam:** press **Use as webcam**, then choose **OBS Virtual Camera** in Zoom, Teams or Meet. OBS Studio must be
installed, because it provides the driver, but does not need to be open. The webcam carries video only (1080p).

If the app or cable fails mid-recording, look for a playable `.recording.mkv` next to your recordings.

## Develop without an iPhone

```
cd laptop
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python tests\fake_phone.py 7799
.venv\Scripts\python -m wiredlens --connect 127.0.0.1:7799
.venv\Scripts\python -m pytest
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, change and share this project for noncommercial purposes.
If you share it, modified or not, include the license and keep this credit line:

> Required Notice: Copyright 2026 Michele Vincenzo Gentile (https://github.com/mivige/WiredLens)

For commercial use, ask for permission first.
