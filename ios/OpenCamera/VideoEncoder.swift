import CoreMedia
import Foundation
import VideoToolbox

/// Hardware H.264/HEVC encoder that writes protocol messages.
final class VideoEncoder {
    let width: Int
    let height: Int
    private let codec: CMVideoCodecType
    private let session: VTCompressionSession
    private let output: (MessageType, Data) -> Void
    private var sentConfig: Data? // only touched from the encoder's serial output

    init?(width: Int, height: Int, settings: StreamSettings, output: @escaping (MessageType, Data) -> Void) {
        self.width = width
        self.height = height
        self.output = output
        codec = settings.hevc ? kCMVideoCodecType_HEVC : kCMVideoCodecType_H264
        var created: VTCompressionSession?
        VTCompressionSessionCreate(allocator: nil, width: Int32(width), height: Int32(height), codecType: codec,
                                   encoderSpecification: nil, imageBufferAttributes: nil, compressedDataAllocator: nil,
                                   outputCallback: nil, refcon: nil, compressionSessionOut: &created)
        guard let created else { return nil }
        session = created
        let properties: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_AllowOpenGOP: false,
            kVTCompressionPropertyKey_ProfileLevel: settings.hevc
                ? kVTProfileLevel_HEVC_Main_AutoLevel : kVTProfileLevel_H264_High_AutoLevel,
            kVTCompressionPropertyKey_AverageBitRate: settings.bitrate,
            kVTCompressionPropertyKey_ExpectedFrameRate: settings.fps,
            kVTCompressionPropertyKey_MaxKeyFrameInterval: settings.fps,
            kVTCompressionPropertyKey_ColorPrimaries: kCMFormatDescriptionColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCMFormatDescriptionTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: kCMFormatDescriptionYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in properties { // one by one: encoders may not support every key
            VTSessionSetProperty(session, key: key, value: value as CFTypeRef)
        }
        VTCompressionSessionPrepareToEncodeFrames(session)
    }

    deinit { VTCompressionSessionInvalidate(session) }

    /// - Parameter microseconds: capture time on the host clock.
    func encode(_ image: CVImageBuffer, microseconds: Int64, forceKeyframe: Bool) {
        let options = forceKeyframe ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        VTCompressionSessionEncodeFrame(
            session, imageBuffer: image, presentationTimeStamp: CMTime(value: microseconds, timescale: 1_000_000),
            duration: .invalid, frameProperties: options, infoFlagsOut: nil
        ) { [weak self] status, _, sample in
            guard status == noErr, let sample else { return }
            self?.emit(sample)
        }
    }

    private func emit(_ sample: CMSampleBuffer) {
        guard let bytes = try? sample.dataBuffer?.dataBytes() else { return }
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]]
        let isKey = !(attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false)
        if isKey, let record = decoderRecord(sample.formatDescription), record != sentConfig {
            sentConfig = record
            var config = Data([codec == kCMVideoCodecType_HEVC ? 2 : 1])
            config.appendBigEndian(UInt16(width))
            config.appendBigEndian(UInt16(height))
            config.append(record)
            output(.config, config)
        }
        guard sentConfig != nil else { return }
        var message = Data(capacity: bytes.count + 9)
        message.appendBigEndian(CMTimeConvertScale(sample.presentationTimeStamp, timescale: 1_000_000, method: .default).value)
        message.append(isKey ? 1 : 0)
        message.append(bytes)
        output(.video, message)
    }

    /// The avcC or hvcC record holding the parameter sets.
    private func decoderRecord(_ description: CMFormatDescription?) -> Data? {
        guard let description else { return nil }
        let atoms = CMFormatDescriptionGetExtension(
            description, extensionKey: kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms) as? [String: Any]
        return atoms?[codec == kCMVideoCodecType_HEVC ? "hvcC" : "avcC"] as? Data
    }
}
