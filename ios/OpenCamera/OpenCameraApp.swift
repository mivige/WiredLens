import AVFoundation
import SwiftUI

@main
struct OpenCameraApp: App {
    @StateObject private var model = AppModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ContentView(model: model)
                .preferredColorScheme(.dark)
                .task { await model.prepare() }
                .onChange(of: phase) { _, phase in
                    // iOS stops the camera and may reclaim sockets in the background.
                    if phase == .active { model.resume() }
                    if phase == .background { model.suspend() }
                }
        }
    }
}

struct ContentView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        ZStack(alignment: .bottom) {
            CameraPreview(session: model.engine.session, hidden: model.screenOff).ignoresSafeArea()
            VStack(spacing: 6) {
                Label(model.recording ? "Recording" : model.connected ? "Connected to laptop" : "Waiting for laptop",
                      systemImage: model.recording ? "record.circle" : model.connected ? "checkmark.circle.fill" : "cable.connector")
                    .font(.headline)
                Text(model.message ?? (model.connected
                    ? "Keep this app open. Choose the camera and record on your laptop."
                    : "Connect the USB cable and open OpenCamera on your laptop."))
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
            .padding()
            .frame(maxWidth: .infinity)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
            .padding()

            // Black pixels are off on OLED screens. Tap to look at the status.
            if model.screenOff {
                Color.black
                    .ignoresSafeArea()
                    .contentShape(Rectangle())
                    .onTapGesture { model.peek() }
                    .accessibilityLabel("Recording. Screen is off to save battery.")
                    .accessibilityHint("Shows the status for a few seconds.")
                    .accessibilityAddTraits(.isButton)
            }
        }
        .background(.black)
        .statusBarHidden(model.screenOff)
        .persistentSystemOverlays(model.screenOff ? .hidden : .automatic)
    }
}

struct CameraPreview: UIViewRepresentable {
    let session: AVCaptureSession
    let hidden: Bool

    final class PreviewView: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
    }

    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView()
        let layer = view.layer as! AVCaptureVideoPreviewLayer
        layer.session = session
        layer.videoGravity = .resizeAspect
        return view
    }

    // Only hidden, not detached: changing the session could disturb the recording.
    func updateUIView(_ view: PreviewView, context: Context) { view.isHidden = hidden }
}

/// Connects the USB server to the camera.
@MainActor
final class AppModel: ObservableObject {
    @Published private(set) var connected = false
    @Published private(set) var message: String?
    @Published private(set) var recording = false
    @Published private(set) var screenOff = false

    let engine: CaptureEngine
    private let server = PhoneServer()
    private var prepared = false
    private var brightness: CGFloat? // to restore when the screen comes back
    private var peekTask: Task<Void, Never>?

    init() {
        engine = CaptureEngine(server: server)
        let engine = engine, server = server
        let name = UIDevice.current.model // main thread only
        server.onConnected = { @Sendable [weak self] in
            server.send(json: ["type": "hello", "version": 1, "name": name,
                               "cameras": CaptureEngine.cameras()])
            Task { @MainActor in self?.setConnected(true) }
        }
        server.onDisconnected = { @Sendable [weak self] in
            engine.stop()
            Task { @MainActor in self?.setConnected(false) }
        }
        server.onMessage = { @Sendable [weak self] message in
            switch message["type"] as? String {
            case "ping":
                server.send(json: ["type": "pong", "id": message["id"] ?? 0, "t": CaptureEngine.nowMicroseconds()])
            case "start":
                if let settings = StreamSettings(message) { engine.start(settings) }
            case "stop": engine.stop()
            case "keyframe": engine.requestKeyframe()
            case "focus": engine.focus(message)
            case "recording":
                let active = message["active"] as? Bool ?? false
                Task { @MainActor in self?.setRecording(active) }
            default: break
            }
        }
        engine.onProblem = { @Sendable [weak self] text in
            if let text { server.send(json: ["type": "error", "message": text]) }
            Task { @MainActor in self?.message = text }
        }
    }

    func prepare() async {
        let camera = await AVCaptureDevice.requestAccess(for: .video)
        let microphone = await AVCaptureDevice.requestAccess(for: .audio)
        if !camera {
            message = "Allow camera access in Settings > Privacy & Security > Camera."
        } else if !microphone {
            message = "Microphone access is off, so only video will be sent."
        }
        prepared = true
        server.start()
    }

    func resume() { if prepared { server.start() } }

    func suspend() {
        setRecording(false) // gives the user their brightness back
        server.stop()
        engine.stop()
    }

    /// Shows the status for a few seconds while recording.
    func peek() {
        setScreenOff(false)
        peekTask?.cancel()
        peekTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            guard !Task.isCancelled, let self, self.recording else { return }
            self.setScreenOff(true)
        }
    }

    private func setRecording(_ value: Bool) {
        peekTask?.cancel()
        recording = value
        setScreenOff(value)
    }

    private func setScreenOff(_ off: Bool) {
        guard off != screenOff else { return }
        screenOff = off
        if off {
            brightness = UIScreen.main.brightness
            UIScreen.main.brightness = 0
        } else if let previous = brightness {
            UIScreen.main.brightness = previous
            brightness = nil
        }
    }

    private func setConnected(_ value: Bool) {
        connected = value
        if !value { setRecording(false) }
        UIApplication.shared.isIdleTimerDisabled = value
    }
}
