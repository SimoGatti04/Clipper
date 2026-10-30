import Foundation
import Security

enum KeychainService {
    private static let service = "org.example.clipper.fireshare"

    static func save(key: String, value: String) {
        let data = value.data(using: .utf8)!
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
        ]
        SecItemDelete(query as CFDictionary)
        var attrs = query
        attrs[kSecValueData as String] = data
        SecItemAdd(attrs as CFDictionary, nil)
    }

    static func load(key: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func delete(key: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
        ]
        SecItemDelete(query as CFDictionary)
    }

    static var serverURL: String? {
        get { load(key: "serverURL") }
        set { newValue.map { save(key: "serverURL", value: $0) } ?? delete(key: "serverURL") }
    }

    static var username: String? {
        get { load(key: "username") }
        set { newValue.map { save(key: "username", value: $0) } ?? delete(key: "username") }
    }

    static var password: String? {
        get { load(key: "password") }
        set { newValue.map { save(key: "password", value: $0) } ?? delete(key: "password") }
    }

    static func clearAll() {
        delete(key: "serverURL")
        delete(key: "username")
        delete(key: "password")
    }
}
