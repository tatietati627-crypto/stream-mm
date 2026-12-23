import Foundation
import Security

final class SessionStore {
    static let profileAdult = "adult"
    static let profileKinoKids = "kino_kids"

    private let defaults = UserDefaults.standard
    private let keychainService = "plus.ikino.ios.session"
    private let keychainAccount = "kino_session_token"

    private enum Keys {
        static let activeProfile = "kino_active_profile_id"
        static let autoplayNext = "kino_autoplay_next"
        static let playIntro = "kino_play_intro"
        static let cachedCatalog = "kino_cached_catalog_data"
    }

    var sessionToken: String? {
        get { readKeychain()?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty }
        set {
            let clean = newValue?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if clean.isEmpty {
                deleteKeychain()
            } else {
                writeKeychain(clean)
            }
        }
    }

    var activeProfileId: String {
        get { defaults.string(forKey: Keys.activeProfile)?.nilIfEmpty ?? Self.profileAdult }
        set { defaults.set(newValue.isEmpty ? Self.profileAdult : newValue, forKey: Keys.activeProfile) }
    }

    var autoplayNext: Bool {
        get { defaults.object(forKey: Keys.autoplayNext) as? Bool ?? true }
        set { defaults.set(newValue, forKey: Keys.autoplayNext) }
    }

    var playIntroOnLaunch: Bool {
        get { defaults.object(forKey: Keys.playIntro) as? Bool ?? false }
        set { defaults.set(newValue, forKey: Keys.playIntro) }
    }

    var cachedCatalogData: Data? {
        get { defaults.data(forKey: Keys.cachedCatalog) }
        set { defaults.set(newValue, forKey: Keys.cachedCatalog) }
    }

    func getLocalFavorites(profileId: String) -> [String] {
        defaults.stringArray(forKey: "favs_\(profileId.isEmpty ? Self.profileAdult : profileId)") ?? []
    }

    func saveLocalFavorites(profileId: String, favorites: [String]) {
        var seen = Set<String>()
        let deduped = favorites.filter { seen.insert($0).inserted }
        defaults.set(Array(deduped.prefix(500)), forKey: "favs_\(profileId.isEmpty ? Self.profileAdult : profileId)")
    }

    func getLocalProgress(profileId: String) -> [String: WatchProgressEntry] {
        let key = "prog_\(profileId.isEmpty ? Self.profileAdult : profileId)"
        guard let data = defaults.data(forKey: key),
              let decoded = try? JSONDecoder().decode([String: WatchProgressEntry].self, from: data) else {
            return [:]
        }
        return decoded
    }

    func saveLocalProgress(profileId: String, progress: [String: WatchProgressEntry]) {
        let key = "prog_\(profileId.isEmpty ? Self.profileAdult : profileId)"
        let sorted = progress.sorted { $0.value.updatedAt > $1.value.updatedAt }.prefix(500)
        var trimmed: [String: WatchProgressEntry] = [:]
        for (k, v) in sorted { trimmed[k] = v }
        if let data = try? JSONEncoder().encode(trimmed) {
            defaults.set(data, forKey: key)
        }
    }

    func clearSession() {
        sessionToken = nil
        activeProfileId = Self.profileAdult
    }

    private func readKeychain() -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: keychainAccount,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private func writeKeychain(_ value: String) {
        let data = Data(value.utf8)
        deleteKeychain()
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: keychainAccount,
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock
        ]
        SecItemAdd(query as CFDictionary, nil)
    }

    private func deleteKeychain() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: keychainAccount
        ]
        SecItemDelete(query as CFDictionary)
    }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}
