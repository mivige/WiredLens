import Foundation
import Network

enum MessageType: UInt8 { case json = 1, config = 2, video = 3, audio = 4 }

extension Data {
    mutating func appendBigEndian<T: FixedWidthInteger>(_ value: T) {
        Swift.withUnsafeBytes(of: value.bigEndian) { append(contentsOf: $0) }
    }
}

/// Serves one laptop at a time over the USB cable. Bound to loopback, which usbmux reaches
/// through the cable, so nothing is exposed on Wi-Fi. The format is described in docs/PROTOCOL.md.
final class PhoneServer {
    static let port: NWEndpoint.Port = 7799
    private static let maxQueuedBytes = 4 << 20

    var onConnected: () -> Void = {}
    var onDisconnected: () -> Void = {}
    var onMessage: ([String: Any]) -> Void = { _ in }

    private let queue = DispatchQueue(label: "opencamera.server")
    private var listener: NWListener?
    private var connection: NWConnection?
    private let lock = NSLock()
    private var queuedBytes = 0

    /// True when the cable cannot keep up, so new frames should be skipped.
    var isCongested: Bool { lock.withLock { queuedBytes > Self.maxQueuedBytes } }

    func start() {
        queue.async { self.listen() }
    }

    func stop() {
        queue.async {
            self.listener?.cancel()
            self.listener = nil
            self.drop()
        }
    }

    func send(json: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: json) else { return }
        send(.json, data)
    }

    func send(_ type: MessageType, _ payload: Data) {
        var message = Data(capacity: payload.count + 5)
        message.appendBigEndian(UInt32(payload.count + 1))
        message.append(type.rawValue)
        message.append(payload)
        let size = message.count
        lock.withLock { queuedBytes += size }
        queue.async {
            guard let connection = self.connection else {
                self.lock.withLock { self.queuedBytes -= size }
                return
            }
            connection.send(content: message, completion: .contentProcessed { _ in
                self.lock.withLock { self.queuedBytes -= size }
            })
        }
    }

    private func listen() {
        guard listener == nil else { return }
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        let parameters = NWParameters(tls: nil, tcp: tcp)
        parameters.allowLocalEndpointReuse = true
        parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: Self.port)
        guard let listener = try? NWListener(using: parameters) else { return retry() }
        self.listener = listener
        listener.newConnectionHandler = { [weak self] in self?.accept($0) }
        listener.stateUpdateHandler = { [weak self, weak listener] state in
            guard let self, case .failed = state, self.listener === listener else { return }
            self.listener?.cancel()
            self.listener = nil
            self.retry()
        }
        listener.start(queue: queue)
    }

    private func retry() {
        queue.asyncAfter(deadline: .now() + 1) { [weak self] in self?.listen() }
    }

    private func accept(_ new: NWConnection) {
        drop()
        connection = new
        new.stateUpdateHandler = { [weak self, weak new] state in
            guard let self, let new, self.connection === new else { return }
            switch state {
            case .ready:
                self.onConnected()
                self.receive(on: new)
            case .failed, .cancelled: self.drop()
            default: break
            }
        }
        new.start(queue: queue)
    }

    private func drop() {
        guard let old = connection else { return }
        connection = nil
        old.cancel()
        onDisconnected()
    }

    private func receive(on connection: NWConnection) {
        connection.receive(minimumIncompleteLength: 5, maximumLength: 5) { [weak self] header, _, _, _ in
            guard let self, self.connection === connection else { return }
            guard let header, header.count == 5 else { return self.drop() }
            let length = header.prefix(4).reduce(0) { $0 << 8 | Int($1) } - 1
            guard (1...65536).contains(length) else { return self.drop() }
            connection.receive(minimumIncompleteLength: length, maximumLength: length) { [weak self] body, _, _, _ in
                guard let self, self.connection === connection else { return }
                guard let body, body.count == length else { return self.drop() }
                if let message = try? JSONSerialization.jsonObject(with: body) as? [String: Any] {
                    self.onMessage(message)
                }
                self.receive(on: connection)
            }
        }
    }
}
