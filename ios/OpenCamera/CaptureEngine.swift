import AVFoundation

struct StreamSettings {
    let camera: String
    let width, height, fps, bitrate: Int
    let hevc: Bool
    let rotation: Double

    init?(_ m: [String: Any]) {
        guard let camera = m["camera"] as? String, let width = m["width"] as? Int, let height = m["height"] as? Int,
              let fps = m["fps"] as? Int, fps > 0, let bitrate = m["bitrate"] as? Int else { return nil }
        self.camera = camera
        self.width = width
        self.height = height
        self.fps = fps
        self.bitrate = bitrate
        hevc = m["codec"] as? String == "hevc"
        rotation = Double(m["rotation"] as? Int ?? 0)
    }
}

/// Captures the chosen camera and the microphone, and sends both to the laptop.
final class CaptureEngine: NSObject {
    let session = AVCaptureSession()
    /// Reports a problem to show, or nil once it is over.
    var onProblem: (String?) -> Void = { _ in }

    private let server: PhoneServer
    private let sessionQueue = DispatchQueue(label: "opencamera.session")
    private let mediaQueue = DispatchQueue(label: "opencamera.media", qos: .userInteractive)
    private let videoOutput = AVCaptureVideoDataOutput()
    private let audioOutput = AVCaptureAudioDataOutput()
    private var videoInput: AVCaptureDeviceInput? // sessionQueue
    private var wantsToRun = false                // sessionQueue
    private var settings: StreamSettings?         // mediaQueue
    private var encoder: VideoEncoder?            // mediaQueue
    private var needsKeyframe = false             // mediaQueue

    init(server: PhoneServer) {
        self.server = server
        super.init()
        session.automaticallyConfiguresCaptureDeviceForWideColor = false
        videoOutput.videoSettings = [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        videoOutput.setSampleBufferDelegate(self, queue: mediaQueue)
        audioOutput.setSampleBufferDelegate(self, queue: mediaQueue)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(interrupted), name: .AVCaptureSessionWasInterrupted, object: session)
        center.addObserver(self, selector: #selector(resumed), name: .AVCaptureSessionInterruptionEnded, object: session)
        center.addObserver(self, selector: #selector(failed), name: .AVCaptureSessionRuntimeError, object: session)
    }

    static func nowMicroseconds() -> Int64 { microseconds(CMClockGetTime(CMClockGetHostTimeClock())) }

    private static func microseconds(_ time: CMTime) -> Int64 {
        CMTimeConvertScale(time, timescale: 1_000_000, method: .default).value
    }

    // MARK: Cameras

    private static func devices() -> [AVCaptureDevice] {
        AVCaptureDevice.DiscoverySession(
            deviceTypes: [.builtInWideAngleCamera, .builtInUltraWideCamera, .builtInTelephotoCamera],
            mediaType: .video, position: .unspecified).devices
    }

    static func cameras() -> [[String: Any]] {
        devices().map { device in
            let sizes = [(3840, 2160, [24, 30]), (1920, 1080, [24, 30, 60]), (1280, 720, [30, 60])]
            let formats: [[String: Any]] = sizes.compactMap { width, height, rates in
                let fps = rates.filter { bestFormat(device, width, height, $0) != nil }
                return fps.isEmpty ? nil : ["width": width, "height": height, "fps": fps]
            }
            return ["id": device.uniqueID, "name": device.localizedName,
                    "position": device.position == .front ? "front" : "back", "formats": formats]
        }
    }

    private static func bestFormat(_ device: AVCaptureDevice, _ width: Int, _ height: Int, _ fps: Int) -> AVCaptureDevice.Format? {
        func maxRate(_ f: AVCaptureDevice.Format) -> Double { f.videoSupportedFrameRateRanges.map(\.maxFrameRate).max() ?? 0 }
        return device.formats.filter { f in
            let size = CMVideoFormatDescriptionGetDimensions(f.formatDescription)
            let pixels = CMFormatDescriptionGetMediaSubType(f.formatDescription)
            return Int(size.width) == width && Int(size.height) == height
                && (pixels == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange || pixels == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange)
                && f.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= Double(fps) && Double(fps) <= $0.maxFrameRate }
        }.min { a, b in
            // Slow-motion formats trade away quality, so take the slowest one that is fast enough.
            (maxRate(a), a.isVideoBinned ? 1 : 0, -a.videoFieldOfView) < (maxRate(b), b.isVideoBinned ? 1 : 0, -b.videoFieldOfView)
        }
    }

    // MARK: Control

    func start(_ new: StreamSettings) {
        sessionQueue.async {
            self.mediaQueue.sync { self.settings = nil; self.encoder = nil }
            do { try self.configure(new) } catch {
                self.onProblem("Could not start the camera: \(error.localizedDescription)")
                return
            }
            self.wantsToRun = true
            if !self.session.isRunning { self.session.startRunning() }
            self.mediaQueue.sync { self.settings = new }
        }
    }

    func stop() {
        sessionQueue.async {
            self.wantsToRun = false
            self.mediaQueue.sync { self.settings = nil; self.encoder = nil }
            if self.session.isRunning { self.session.stopRunning() }
        }
    }

    func requestKeyframe() { mediaQueue.async { self.needsKeyframe = true } }

    private struct Problem: LocalizedError {
        let errorDescription: String?
        init(_ text: String) { errorDescription = text }
    }

    private func configure(_ s: StreamSettings) throws {
        guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else {
            throw Problem("allow camera access in the iPhone's Settings.")
        }
        guard let device = Self.devices().first(where: { $0.uniqueID == s.camera }),
              let format = Self.bestFormat(device, s.width, s.height, s.fps) else {
            throw Problem("this camera does not support that quality.")
        }
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .inputPriority

        if videoInput?.device.uniqueID != device.uniqueID {
            let input = try AVCaptureDeviceInput(device: device)
            if let old = videoInput { session.removeInput(old) }
            videoInput = nil
            guard session.canAddInput(input) else { throw Problem("the camera is not available.") }
            session.addInput(input)
            videoInput = input
        }
        if !session.outputs.contains(videoOutput) {
            guard session.canAddOutput(videoOutput) else { throw Problem("the camera is not available.") }
            session.addOutput(videoOutput)
        }
        if !session.outputs.contains(audioOutput), AVCaptureDevice.authorizationStatus(for: .audio) == .authorized,
           let microphone = AVCaptureDevice.default(for: .audio) {
            let input = try AVCaptureDeviceInput(device: microphone)
            if session.canAddInput(input), session.canAddOutput(audioOutput) {
                session.addInput(input)
                session.addOutput(audioOutput)
            }
        }

        try device.lockForConfiguration()
        device.activeFormat = format
        let frame = CMTime(value: 1, timescale: CMTimeScale(s.fps))
        device.activeVideoMinFrameDuration = frame
        device.activeVideoMaxFrameDuration = frame
        if format.supportedColorSpaces.contains(.sRGB) { device.activeColorSpace = .sRGB }
        device.unlockForConfiguration()

        if let connection = videoOutput.connection(with: .video) {
            if connection.isVideoRotationAngleSupported(s.rotation) { connection.videoRotationAngle = s.rotation }
            if connection.isVideoMirroringSupported {
                connection.automaticallyAdjustsVideoMirroring = false
                connection.isVideoMirrored = false
            }
        }
    }

    // MARK: Interruptions

    @objc private func interrupted() {
        onProblem("The iPhone paused the camera, for example for a call or because it is too hot.")
    }

    @objc private func resumed() { onProblem(nil) }

    @objc private func failed(_ note: Notification) {
        let error = note.userInfo?[AVCaptureSessionErrorKey] as? Error
        onProblem("Camera error: \(error?.localizedDescription ?? "unknown"). Restarting.")
        sessionQueue.asyncAfter(deadline: .now() + 0.5) {
            if self.wantsToRun, !self.session.isRunning { self.session.startRunning() }
        }
    }
}

// MARK: - Media

extension CaptureEngine: AVCaptureVideoDataOutputSampleBufferDelegate, AVCaptureAudioDataOutputSampleBufferDelegate {
    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let settings else { return }
        // Both streams use the session's clock; the laptop syncs against the host clock.
        let host = CMClockGetHostTimeClock()
        let time = Self.microseconds(CMSyncConvertTime(
            sample.presentationTimeStamp, from: session.synchronizationClock ?? host, to: host))
        if output === videoOutput { sendVideo(sample, time, settings) } else { sendAudio(sample, time) }
    }

    private func sendVideo(_ sample: CMSampleBuffer, _ time: Int64, _ settings: StreamSettings) {
        // Skipping before the encoder keeps the stream decodable.
        guard let image = sample.imageBuffer, !server.isCongested else { return }
        let width = CVPixelBufferGetWidth(image), height = CVPixelBufferGetHeight(image)
        if encoder?.width != width || encoder?.height != height {
            let server = server
            encoder = VideoEncoder(width: width, height: height, settings: settings) { server.send($0, $1) }
            if encoder == nil {
                self.settings = nil
                onProblem("This iPhone could not start the video encoder with these settings.")
                return
            }
        }
        encoder?.encode(image, microseconds: time, forceKeyframe: needsKeyframe)
        needsKeyframe = false
    }

    private func sendAudio(_ sample: CMSampleBuffer, _ time: Int64) {
        // Capture outputs deliver interleaved 16-bit PCM on iOS.
        guard let format = sample.formatDescription?.audioStreamBasicDescription, format.mBitsPerChannel == 16,
              let pcm = try? sample.dataBuffer?.dataBytes() else { return }
        var message = Data(capacity: pcm.count + 13)
        message.appendBigEndian(time)
        message.appendBigEndian(UInt32(format.mSampleRate))
        message.append(UInt8(format.mChannelsPerFrame))
        message.append(pcm)
        server.send(.audio, message)
    }
}
