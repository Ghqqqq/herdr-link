import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Makes a picture ready to send: a format that every assistant reads, not larger
/// than they can use, and without the place where it was taken. Pure, tested.
enum PictureRules {
    struct Ready {
        var data: Data
        var type: UTType
        /// Width by height, as it is seen.
        var shape: Double
    }

    static let side = 2048

    /// nil: nothing that can be read as a picture. It goes as an ordinary file then.
    static func ready(_ data: Data) -> Ready? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let type = CGImageSourceGetType(source).flatMap({ UTType($0 as String) }), type.conforms(to: .image), !type.conforms(to: .rawImage),
              let facts = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = facts[kCGImagePropertyPixelWidth] as? Int, let height = facts[kCGImagePropertyPixelHeight] as? Int else { return nil }
        let isTurned = (facts[kCGImagePropertyOrientation] as? Int ?? 1) > 4
        let shape = Double(isTurned ? height : width) / Double(max(1, isTurned ? width : height))
        let longest = max(width, height), isScreen = isScreenshot(type, facts, data.count)
        let goal = isScreen ? longest : min(longest, side)
        let isKnown = [UTType.jpeg, .png, .gif, .webP].contains(type), moves = CGImageSourceGetCount(source) > 1
        if isKnown, moves || goal == longest && !saysPlace(facts) { return Ready(data: data, type: type, shape: shape) }
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                        kCGImageSourceThumbnailMaxPixelSize: goal]
        let result = NSMutableData(), end: UTType = type == .png && isScreen ? .png : .jpeg
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              let target = CGImageDestinationCreateWithData(result, end.identifier as CFString, 1, nil) else { return nil }
        // Only the picture itself. All that the camera has noted stays here.
        CGImageDestinationAddImage(target, image, [kCGImageDestinationLossyCompressionQuality: isScreen ? 0.92 : 0.82] as CFDictionary)
        return CGImageDestinationFinalize(target) ? Ready(data: result as Data, type: end, shape: shape) : nil
    }

    /// Small letters have to stay readable. iOS writes the word itself, and a PNG is a screen or a drawing.
    private static func isScreenshot(_ type: UTType, _ facts: [CFString: Any], _ size: Int) -> Bool {
        if type == .png, size <= FileRules.each { return true }
        let exif = facts[kCGImagePropertyExifDictionary] as? [CFString: Any]
        return exif?[kCGImagePropertyExifUserComment] as? String == "Screenshot"
    }

    private static func saysPlace(_ facts: [CFString: Any]) -> Bool {
        facts[kCGImagePropertyGPSDictionary] != nil || facts[kCGImagePropertyIPTCDictionary] != nil
    }

    /// A small one for the screen. From any thread.
    static func small(_ url: URL, side: CGFloat) -> CGImage? { CGImageSourceCreateWithURL(url as CFURL, nil).flatMap { small($0, side) } }
    static func small(_ data: Data, side: CGFloat) -> CGImage? { CGImageSourceCreateWithData(data as CFData, nil).flatMap { small($0, side) } }

    private static func small(_ source: CGImageSource, _ side: CGFloat) -> CGImage? {
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                        kCGImageSourceShouldCacheImmediately: true, kCGImageSourceThumbnailMaxPixelSize: side]
        return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
    }
}
