import Foundation
import Security
#if HERDR_NODE && !canImport(HerdrNode)
#error("Incomplete HerdrNode build. Rebuild the two-slice XCFramework.")
#endif
#if canImport(HerdrNode)
import HerdrNode
#endif

struct NodeSnapshot: Decodable, Sendable {
    let state: String
    var login: String?
    var id: String?
    var owner: UInt64?
}

protocol NodeDriver: AnyObject {
    var available: Bool { get }
    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void)
}

enum NodeAction { case start, status, login, path, stop, signOut }

/// Keep all tsnet lifecycle and Keychain operations off the main actor, in order.
/// Only stable numeric handles cross this boundary. No Go or Swift pointer escapes.
final class NativeNode: NodeDriver, @unchecked Sendable {
    private let queue = DispatchQueue(label: "HerdrLink.node.lifecycle")
    private var owner: UInt64 = 0
    var available: Bool {
        #if canImport(HerdrNode)
        true
        #else
        false
        #endif
    }

    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void) {
        queue.async { [self] in
            let value = run(action)
            DispatchQueue.main.async { reply(value) }
        }
    }

    private func run(_ action: NodeAction) -> NodeSnapshot {
        #if canImport(HerdrNode)
        let failed = NodeSnapshot(state: "failed")
        if action == .stop || action == .signOut {
            let ok = owner == 0 || HLNodeStop(owner, action == .signOut ? 1 : 0) == 0
            owner = 0
            if action == .signOut {
                do { try NodeIdentity.erase() } catch { return NodeSnapshot(state: "locked") }
            }
            return NodeSnapshot(state: ok ? "signedOut" : "localOnly")
        }
        if owner == 0 {
            guard action == .start || action == .login else { return failed }
            do {
                let folder = try NodeIdentity.directory()
                var key = try NodeIdentity.key(in: folder)
                defer { key.resetBytes(in: key.startIndex..<key.endIndex) }
                owner = key.withUnsafeMutableBytes { bytes in
                    folder.path.withCString { HLNodeStart(UnsafeMutablePointer(mutating: $0), bytes.baseAddress, 32) }
                }
            } catch { return NodeSnapshot(state: "locked") }
            guard owner != 0 else { return failed }
        }
        if action == .path { HLNodePath(owner) }
        if action == .login && HLNodeLogin(owner) != 0 { return failed }
        var data = Data(count: 16384)
        let count = data.withUnsafeMutableBytes { HLNodeStatus(owner, $0.baseAddress, Int32($0.count)) }
        guard count > 0, var value = try? JSONDecoder().decode(NodeSnapshot.self, from: data.prefix(Int(count))),
              value.state != "failed" else {
            // A protected-file write can fail on lock. A failed vault must be
            // reopened after unlocking, never reused or replaced.
            _ = HLNodeStop(owner, 0)
            owner = 0
            return failed
        }
        value.owner = owner
        return value
        #else
        return NodeSnapshot(state: "unavailable")
        #endif
    }
}

#if canImport(HerdrNode)
private enum NodeIdentity {
    enum Issue: Error { case inaccessible }
    static var item: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "local.herdr.handheld.node",
         kSecAttrAccount as String: "identity-v1", kSecAttrSynchronizable as String: false]
    }

    static func directory() throws -> URL {
        var dir = URL.applicationSupportDirectory.appending(path: "NodeIdentity", directoryHint: .isDirectory)
        let fm = FileManager.default
        // The node goes on behind a locked screen and has to be able to write there. What it writes
        // is sealed with a key from the Keychain, which only an unlocked phone gives out.
        let protection: [FileAttributeKey: Any] = [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
        try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: protection)
        try fm.setAttributes(protection, ofItemAtPath: dir.path)
        for name in try fm.contentsOfDirectory(atPath: dir.path) { try? fm.setAttributes(protection, ofItemAtPath: dir.appending(path: name).path) }
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try dir.setResourceValues(values)
        return dir
    }

    static func key(in folder: URL) throws -> Data {
        var query = item
        query[kSecReturnData as String] = true
        var value: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &value)
        if status == errSecSuccess, let bytes = value as? Data, bytes.count == 32 { return bytes }
        // A locked or restored phone must never silently get a replacement identity.
        guard status == errSecItemNotFound,
              try !FileManager.default.contentsOfDirectory(atPath: folder.path).contains(where: { $0.hasPrefix("identity.bin") })
        else { throw Issue.inaccessible }
        var key = Data(count: 32)
        guard key.withUnsafeMutableBytes({ SecRandomCopyBytes(kSecRandomDefault, $0.count, $0.baseAddress!) }) == errSecSuccess
        else { throw Issue.inaccessible }
        var add = item
        add[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        add[kSecValueData as String] = key
        guard SecItemAdd(add as CFDictionary, nil) == errSecSuccess else { throw Issue.inaccessible }
        return key
    }

    // Only explicit sign-out erases this identity. Forgetting a Mac just unpairs it.
    static func erase() throws {
        let dir = try directory()
        let status = SecItemDelete(item as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw Issue.inaccessible }
        try FileManager.default.removeItem(at: dir)
    }
}
#endif

final class DisabledNode: NodeDriver {
    let available = false
    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void) {}
}
