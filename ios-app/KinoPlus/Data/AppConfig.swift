import Foundation

enum AppConfig {
    static let apiBaseURL = "https://ikino.plus"
    static let posterWallURL = URL(string: "https://ikino.plus/assets/poster_wall.jpg")!

    static var versionName: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0"
    }

    static var githubRepo: String {
        let raw = (Bundle.main.infoDictionary?["KinoGitHubRepo"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.contains("$(") { return "" }
        return raw
    }

    static var userAgent: String {
        "KinoPlusIOS/\(versionName) (iOS; Mobile; Native)"
    }

    static func streamHeaders(sessionToken: String?) -> [String: String] {
        var headers: [String: String] = [
            "Origin": apiBaseURL,
            "Referer": "\(apiBaseURL)/",
            "User-Agent": userAgent
        ]
        if let token = sessionToken, !token.isEmpty {
            headers["Authorization"] = "Bearer \(token)"
        }
        return headers
    }
}
