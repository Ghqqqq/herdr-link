import AVFoundation
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

/// The small key at the editor: photos, camera, files, and a picture that was copied.
struct FilesKey: View {
    let id: SessionID
    let focus: EditorFocus
    @Environment(AppModel.self) private var app
    @State private var picks: Pick?
    @State private var photos: [PhotosPickerItem] = []
    /// The keyboard was up before something covered it.
    @State private var wasWriting = false

    private enum Pick { case photos, camera, files }

    var body: some View {
        Menu {
            Button("照片", systemImage: "photo.on.rectangle") { open(.photos) }
            // An entry that cannot do anything does not appear.
            if UIImagePickerController.isSourceTypeAvailable(.camera) { Button("拍照", systemImage: "camera") { open(.camera) } }
            Button("文件", systemImage: "folder") { open(.files) }
            // Always there. Whoever has asked for the clipboard once is asked by UIKit again each time the app
            // comes to the front, on the main thread, and on a real phone that has taken 1.2 seconds.
            Button("粘贴图片", systemImage: "doc.on.clipboard") {
                take(Clipboard.pictures(), orSay: "剪贴板里没有图片")
            }
        } label: {
            Image(systemName: "plus").font(.system(size: 17, weight: .semibold)).foregroundStyle(Tone.ink)
                .frame(width: Size.touch, height: Size.bar).contentShape(Rectangle())
        }
        .buttonStyle(.fade).accessibilityLabel("添加照片或文件").accessibilityIdentifier("addFiles").largeSymbol("plus", "添加照片或文件")
        .photosPicker(isPresented: shows(.photos), selection: $photos, maxSelectionCount: max(1, FileRules.most - app.store.files(in: id).count),
                      selectionBehavior: .ordered, matching: .images, preferredItemEncoding: .current)
        .fileImporter(isPresented: shows(.files), allowedContentTypes: [.data], allowsMultipleSelection: true) { result in
            guard case .success(let urls) = result else { return }
            take(urls.map { url in FileChoice(isPicture: UTType(filenameExtension: url.pathExtension)?.conforms(to: .image) == true) { try FileDesk.copy(url) } })
        }
        .fullScreenCover(isPresented: shows(.camera)) {
            Camera { image in
                picks = nil
                guard let image else { return }
                take([FileChoice {
                    let place = try FileDesk.draft("photo.jpg")
                    try (image.jpegData(compressionQuality: 0.95) ?? Data()).write(to: place)
                    return place
                }])
            }
            .ignoresSafeArea()
        }
        .onChange(of: photos) { _, items in
            guard !items.isEmpty else { return }
            photos = []
            take(items.map { item in
                FileChoice {
                    guard let photo = try await item.loadTransferable(type: PickedPhoto.self) else { throw CocoaError(.fileReadUnknown) }
                    return photo.url
                }
            })
        }
        .onChange(of: picks == nil) { _, isOver in
            guard isOver, wasWriting else { return }
            wasWriting = false
            Task { try? await Task.sleep(for: .milliseconds(350)); focus.focus() }
        }
    }

    private func shows(_ pick: Pick) -> Binding<Bool> { Binding { picks == pick } set: { if !$0, picks == pick { picks = nil } } }

    private func open(_ pick: Pick) {
        #if DEBUG && targetEnvironment(simulator)
        if let drawn = DrawnFiles.asked { return take(drawn) }
        #endif
        if app.store.files(in: id).count >= FileRules.most { return app.store.of(id).desk.say("一条消息最多带 \(FileRules.most) 个文件", in: id) }
        if pick == .camera, [.denied, .restricted].contains(AVCaptureDevice.authorizationStatus(for: .video)) {
            return app.store.of(id).desk.say("现在不能用相机。请在系统设置里允许 Herdr Link 使用相机", in: id)
        }
        wasWriting = focus.isActive
        picks = pick
    }

    private func take(_ choices: [FileChoice], orSay note: String? = nil) {
        if choices.isEmpty, let note { app.store.of(id).desk.say(note, in: id) }
        app.store.of(id).desk.take(choices, for: id)
    }
}

/// A photo as it lies in the library, under its own name.
private struct PickedPhoto: Transferable {
    let url: URL
    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .image) { PickedPhoto(url: try FileDesk.copy($0.file)) }
    }
}

/// Pictures that were copied somewhere else.
@MainActor enum Clipboard {
    /// Take the providers during the paste. FileDesk reserves their recipient before loading any bytes.
    static func pictures() -> [FileChoice] {
        pictures(from: UIPasteboard.general.itemProviders)
    }

    static func pictures(from providers: [NSItemProvider]) -> [FileChoice] {
        providers.prefix(FileRules.most + 1).compactMap { provider in
            let types = provider.registeredTypeIdentifiers.compactMap { UTType($0) }.filter { $0.conforms(to: .image) }
            guard !types.isEmpty else { return nil }
            let picture = Picture(provider)
            return FileChoice {
                for type in types {
                    try Task.checkCancellation()
                    guard let data = await picture.read(type), !data.isEmpty else { continue }
                    let place = try FileDesk.draft("pasted." + (type.preferredFilenameExtension ?? "png"))
                    try data.write(to: place)
                    return place
                }
                throw CocoaError(.fileReadUnknown)
            }
        }
    }

    private actor Picture {
        let provider: NSItemProvider
        init(_ provider: NSItemProvider) { self.provider = provider }

        func read(_ type: UTType) async -> Data? {
            await withCheckedContinuation { resume in
                provider.loadDataRepresentation(forTypeIdentifier: type.identifier) { data, _ in resume.resume(returning: data) }
            }
        }
    }
}

/// The camera of the system.
private struct Camera: UIViewControllerRepresentable {
    let done: (UIImage?) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(done: done) }

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ picker: UIImagePickerController, context: Context) {}

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let done: (UIImage?) -> Void
        init(done: @escaping (UIImage?) -> Void) { self.done = done }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            done(info[.originalImage] as? UIImage)
        }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { done(nil) }
    }
}

#if DEBUG && targetEnvironment(simulator)
/// `--choose picture,wide,heavy,document,large`: the key brings these drawn files instead
/// of asking the system for some, so that tests need no library.
@MainActor enum DrawnFiles {
    static var asked: [FileChoice]? {
        let words = ProcessInfo.processInfo.arguments
        guard let place = words.firstIndex(of: "--choose"), place + 1 < words.count else { return nil }
        return words[place + 1].split(separator: ",").map { make(String($0)) }
    }

    private static func noise(_ side: Int) -> CGImage? {
        let bytes = Data((0..<side * side * 4).map { _ in UInt8.random(in: 0...255) })
        return CGDataProvider(data: bytes as CFData).flatMap {
            CGImage(width: side, height: side, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: side * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue), provider: $0, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
        }
    }

    private static func make(_ kind: String) -> FileChoice {
        switch kind {
        case "document":
            let data = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 400, height: 540)).pdfData { page in
                page.beginPage()
                ("Atlas" as NSString).draw(at: CGPoint(x: 40, y: 60), withAttributes: [.font: UIFont.boldSystemFont(ofSize: 30)])
            }
            return FileChoice(isPicture: false) {
                let place = try FileDesk.draft("atlas-notes.pdf")
                try data.write(to: place)
                return place
            }
        case "large":
            return FileChoice(isPicture: false) {
                let place = try FileDesk.draft("atlas-recording.mov")
                try Data(count: 31 << 20).write(to: place)
                return try FileDesk.copy(place)
            }
        default:
            // Dots of chance cannot be packed, so this one takes its time.
            let isWide = kind == "wide", isHeavy = kind == "heavy"
            let size = isHeavy ? CGSize(width: 900, height: 900) : isWide ? CGSize(width: 1600, height: 900) : CGSize(width: 1179, height: 2556)
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            let data = UIGraphicsImageRenderer(size: size, format: format).pngData { context in
                let colors = isWide ? [UIColor.systemTeal, .systemIndigo] : [UIColor.systemOrange, .systemPink]
                colors[1].setFill(); context.fill(CGRect(origin: .zero, size: size))
                colors[0].setFill(); context.cgContext.fillEllipse(in: CGRect(x: size.width * 0.2, y: size.height * 0.25, width: size.width * 0.6, height: size.width * 0.6))
                if isHeavy, let dots = noise(900) { context.cgContext.draw(dots, in: CGRect(origin: .zero, size: size)) }
                ("Atlas" as NSString).draw(at: CGPoint(x: 80, y: 120), withAttributes: [.font: UIFont.systemFont(ofSize: 150, weight: .bold), .foregroundColor: UIColor.white])
            }
            return FileChoice {
                let place = try FileDesk.draft(isWide ? "map.png" : "screen.png")
                try data.write(to: place)
                return place
            }
        }
    }
}
#endif
