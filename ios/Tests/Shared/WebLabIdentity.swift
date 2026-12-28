import Foundation
import Security

extension WebLab {
    /// A certificate for `localhost` that nobody has signed, made for these tests only.
    static func identity() -> SecIdentity? {
        guard let data = Data(base64Encoded: bundle, options: .ignoreUnknownCharacters) else { return nil }
        var items: CFArray?
        guard SecPKCS12Import(data as CFData, [kSecImportExportPassphrase as String: "lab"] as CFDictionary, &items) == errSecSuccess,
              let first = (items as? [[String: Any]])?.first, let identity = first[kSecImportItemIdentity as String] else { return nil }
        return (identity as! SecIdentity)
    }

    private static let bundle = """
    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
    """
}
