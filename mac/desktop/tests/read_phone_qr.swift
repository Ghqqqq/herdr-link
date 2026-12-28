// Read the encoder's modules back with Apple's independent QR decoder.
import CoreML
import Foundation
import Vision

struct Sample: Decodable {
    let text: String
    let rows: [[Bool]]
}

func read(_ sample: Sample) throws -> Bool {
    let n = sample.rows.count, scale = 10
    let size = (n + 8) * scale
    // Supply Vision's native luma plane directly. No GPU or image conversion required.
    var image: CVPixelBuffer?
    guard CVPixelBufferCreate(nil, size, size, kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
                              nil, &image) == kCVReturnSuccess, let buffer = image else { return false }
    CVPixelBufferLockBaseAddress(buffer, [])
    let stride = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
    let dest = CVPixelBufferGetBaseAddressOfPlane(buffer, 0)!
    memset(dest, 255, stride * size)
    memset(CVPixelBufferGetBaseAddressOfPlane(buffer, 1)!, 128, CVPixelBufferGetBytesPerRowOfPlane(buffer, 1) * size/2)
    for y in 0..<n {
        for x in 0..<n where sample.rows[y][x] {
            for dy in 0..<scale {
                let offset = ((y + 4) * scale + dy) * stride + (x + 4) * scale
                memset(dest + offset, 0, scale)
            }
        }
    }
    CVPixelBufferUnlockBaseAddress(buffer, [])
    let request = VNDetectBarcodesRequest()
    request.revision = 1 // The original detector works on a flat, unscaled symbol.
    request.symbologies = [.qr]
    if #available(macOS 14, *) {
        for device in MLComputeDevice.allComputeDevices {
            if case .cpu = device { request.setComputeDevice(device, for: .main) }
        }
    }
    try VNImageRequestHandler(cvPixelBuffer: buffer).perform([request])
    return request.results?.first?.payloadStringValue == sample.text
}

do {
    let samples = try JSONDecoder().decode([Sample].self, from: FileHandle.standardInput.readDataToEndOfFile())
    for sample in samples {
        if try !read(sample) { exit(1) }
    }
} catch { exit(2) }
