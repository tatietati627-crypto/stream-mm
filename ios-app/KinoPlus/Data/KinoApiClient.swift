import Foundation

enum KinoAPIError: LocalizedError {
    case message(String)

    var errorDescription: String? {
        switch self {
        case .message(let msg): return msg
        }
    }
}

final class KinoApiClient {
    private let baseURL: String
    private let session: URLSession
    private let sessionStore: SessionStore

    init(sessionStore: SessionStore, baseURL: String = AppConfig.apiBaseURL) {
        self.sessionStore = sessionStore
        self.baseURL = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 18
        cfg.timeoutIntervalForResource = 30
        cfg.httpAdditionalHeaders = [
            "User-Agent": AppConfig.userAgent,
            "Accept": "application/json"
        ]
        self.session = URLSession(configuration: cfg)
    }

    private func makeRequest(_ path: String, method: String = "GET", jsonBody: [String: Any]? = nil) throws -> URLRequest {
        let urlStr = path.hasPrefix("http") ? path : "\(baseURL)\(path)"
        guard let url = URL(string: urlStr) else {
            throw KinoAPIError.message("Некорректный адрес запроса")
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("KinoPlusIOS", forHTTPHeaderField: "X-Requested-With")
        req.setValue(baseURL, forHTTPHeaderField: "Origin")
        req.setValue("\(baseURL)/", forHTTPHeaderField: "Referer")
        if let token = sessionStore.sessionToken, !token.isEmpty {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let body = jsonBody {
            req.setValue("application/json; charset=utf-8", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        return req
    }

    private func extractSessionCookie(from response: URLResponse) {
        guard let http = response as? HTTPURLResponse else { return }
        var setCookieHeaders: [String] = []
        for (k, v) in http.allHeaderFields {
            if String(describing: k).lowercased() == "set-cookie" {
                setCookieHeaders.append(String(describing: v))
            }
        }
        if let url = http.url, let cookies = HTTPCookieStorage.shared.cookies(for: url) {
            for cookie in cookies where cookie.name == "kino_session" && cookie.value.count >= 20 {
                sessionStore.sessionToken = cookie.value
                return
            }
        }
        for raw in setCookieHeaders {
            let parts = raw.components(separatedBy: ",")
            for chunk in parts {
                let first = chunk.components(separatedBy: ";").first?.trimmingCharacters(in: .whitespaces) ?? ""
                if first.hasPrefix("kino_session=") {
                    let value = String(first.dropFirst("kino_session=".count)).trimmingCharacters(in: .whitespaces)
                    if value.count >= 20 {
                        sessionStore.sessionToken = value
                    }
                }
            }
        }
    }

    private func parseJSONObject(_ data: Data) -> [String: Any] {
        (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
    }

    func fetchAuthMe() async throws -> AuthMePayload {
        let req = try makeRequest("/api/auth/me")
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            throw KinoAPIError.message("HTTP \(code)")
        }
        let json = parseJSONObject(data)
        let userObj = json["user"] as? [String: Any]
        return AuthMePayload(
            configured: json["configured"] as? Bool ?? false,
            resendEnabled: json["resend_enabled"] as? Bool ?? false,
            requireAuthToWatch: json["require_auth_to_watch"] as? Bool ?? false,
            botUsername: json["bot_username"] as? String ?? "",
            authenticated: (json["authenticated"] as? Bool ?? false) && userObj != nil,
            user: userObj.map { UserAccount.fromJSON($0) }
        )
    }

    func parseCatalogData(_ data: Data) -> CatalogPayload {
        let json = parseJSONObject(data)
        let arr = json["items"] as? [[String: Any]] ?? []
        let items = arr.map { MediaItem.fromJSON($0) }.filter { !$0.seasons.isEmpty }
        var intro: IntroInfo? = nil
        if let introObj = json["intro"] as? [String: Any], (introObj["enabled"] as? Bool ?? false) {
            let url = MediaItem.resolveMediaURLString(JSONHelp.stringOrNil(introObj["url"]))
                ?? MediaItem.resolveMediaURLString(JSONHelp.stringOrNil(introObj["path"]))
            if let url = url, !url.isEmpty {
                intro = IntroInfo(
                    enabled: true,
                    url: url,
                    path: introObj["path"] as? String ?? "",
                    duration: JSONHelp.doubleOrNil(introObj["duration"])
                )
            }
        }
        return CatalogPayload(
            items: items,
            intro: intro,
            requiresAuth: json["requires_auth"] as? Bool ?? false,
            requireAuthToWatch: json["require_auth_to_watch"] as? Bool ?? false,
            botUsername: json["bot_username"] as? String ?? ""
        )
    }

    func fetchCatalog() async throws -> CatalogPayload {
        let req = try makeRequest("/api/miniapp/catalog")
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            throw KinoAPIError.message("Ошибка загрузки каталога (HTTP \(code))")
        }
        let parsed = parseCatalogData(data)
        if !parsed.items.isEmpty {
            sessionStore.cachedCatalogData = data
        }
        return parsed
    }

    func enrichItemMetadata(_ item: MediaItem) async -> MediaItem? {
        var comps = URLComponents(string: "\(baseURL)/api/miniapp/tmdb")
        var qItems = [
            URLQueryItem(name: "bot_id", value: item.botId),
            URLQueryItem(name: "title", value: item.title)
        ]
        if let kpId = item.kpId { qItems.append(URLQueryItem(name: "kp_id", value: String(kpId))) }
        if let year = item.year { qItems.append(URLQueryItem(name: "year", value: String(year))) }
        comps?.queryItems = qItems
        guard let url = comps?.url,
              let req = try? makeRequest(url.absoluteString),
              let (data, resp) = try? await session.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200...299).contains(http.statusCode) else {
            return nil
        }
        let json = parseJSONObject(data)
        if let found = json["found"] as? Bool, !found { return nil }
        let target = json["item"] as? [String: Any] ?? json
        return item.enriched(from: target)
    }

    func createQrSession(deviceLabel: String = "Kino+ iOS") async throws -> QrChallenge {
        let req = try makeRequest("/api/auth/qr/create", method: "POST", jsonBody: ["device_label": deviceLabel])
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let json = parseJSONObject(data)
        guard (200...299).contains(code), (json["ok"] as? Bool ?? false),
              let qrToken = json["qr_token"] as? String,
              let claimSecret = json["claim_secret"] as? String else {
            throw KinoAPIError.message(json["error"] as? String ?? "Не удалось создать QR-код")
        }
        return QrChallenge(
            qrToken: qrToken,
            claimSecret: claimSecret,
            expiresIn: JSONHelp.intOrNil(json["expires_in"]) ?? 300
        )
    }

    func pollQrStatus(qrToken: String, claimSecret: String) async throws -> QrPollResult {
        var comps = URLComponents(string: "\(baseURL)/api/auth/qr/status")
        comps?.queryItems = [
            URLQueryItem(name: "token", value: qrToken),
            URLQueryItem(name: "secret", value: claimSecret)
        ]
        guard let url = comps?.url else { throw KinoAPIError.message("Ошибка URL") }
        let req = try makeRequest(url.absoluteString)
        let (data, resp) = try await session.data(for: req)
        extractSessionCookie(from: resp)
        let json = parseJSONObject(data)
        return QrPollResult(
            status: json["status"] as? String ?? "pending",
            user: (json["user"] as? [String: Any]).map { UserAccount.fromJSON($0) },
            error: JSONHelp.stringOrNil(json["error"])
        )
    }

    func sendEmailCode(_ email: String) async throws -> Int {
        let req = try makeRequest(
            "/api/auth/email/send",
            method: "POST",
            jsonBody: ["email": email.trimmingCharacters(in: .whitespaces), "mode": "login"]
        )
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let json = parseJSONObject(data)
        guard (200...299).contains(code), (json["ok"] as? Bool ?? false) else {
            throw KinoAPIError.message(json["error"] as? String ?? "Не удалось отправить код")
        }
        return JSONHelp.intOrNil(json["resend_after"]) ?? 45
    }

    func verifyEmailCode(email: String, code: String) async throws -> UserAccount {
        let req = try makeRequest(
            "/api/auth/email/verify",
            method: "POST",
            jsonBody: [
                "email": email.trimmingCharacters(in: .whitespaces),
                "code": code.trimmingCharacters(in: .whitespaces),
                "mode": "login"
            ]
        )
        let (data, resp) = try await session.data(for: req)
        extractSessionCookie(from: resp)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let json = parseJSONObject(data)
        guard (200...299).contains(status), (json["ok"] as? Bool ?? false),
              let userObj = json["user"] as? [String: Any] else {
            throw KinoAPIError.message(json["error"] as? String ?? "Неверный код")
        }
        return UserAccount.fromJSON(userObj)
    }

    func verifyTelegramCode(_ code: String) async throws -> UserAccount {
        let req = try makeRequest(
            "/api/auth/telegram/verify",
            method: "POST",
            jsonBody: ["code": code.trimmingCharacters(in: .whitespaces), "mode": "login"]
        )
        let (data, resp) = try await session.data(for: req)
        extractSessionCookie(from: resp)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let json = parseJSONObject(data)
        guard (200...299).contains(status), (json["ok"] as? Bool ?? false),
              let userObj = json["user"] as? [String: Any] else {
            throw KinoAPIError.message(json["error"] as? String ?? "Неверный код из бота")
        }
        return UserAccount.fromJSON(userObj)
    }

    func verifyParentPin(_ pin: String) async throws -> Bool {
        let req = try makeRequest(
            "/api/profile/pin",
            method: "POST",
            jsonBody: ["action": "verify", "pin": pin.trimmingCharacters(in: .whitespaces)]
        )
        let (data, resp) = try await session.data(for: req)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let json = parseJSONObject(data)
        guard (200...299).contains(status) else {
            throw KinoAPIError.message(json["error"] as? String ?? "Неверный PIN-код")
        }
        return json["ok"] as? Bool ?? true
    }

    func syncLibrary(profileId: String, favorites: [String], progress: [String: WatchProgressEntry]) async {
        var progDict: [String: Any] = [:]
        for (k, v) in progress.sorted(by: { $0.value.updatedAt > $1.value.updatedAt }).prefix(500) {
            progDict[k] = v.toJSON()
        }
        var payload: [String: Any] = [
            "favorites": Array(Set(favorites).prefix(500)),
            "progress": progDict
        ]
        if profileId != SessionStore.profileAdult {
            payload["profile_id"] = profileId
        }
        guard let req = try? makeRequest("/api/profile/sync", method: "POST", jsonBody: payload) else { return }
        _ = try? await session.data(for: req)
    }

    func logout() async {
        if let req = try? makeRequest("/api/auth/logout", method: "POST", jsonBody: [:]) {
            _ = try? await session.data(for: req)
        }
        sessionStore.clearSession()
    }

    func checkLatestIOSRelease() async -> AppReleaseInfo? {
        let repo = AppConfig.githubRepo
        guard !repo.isEmpty, repo.contains("/"),
              let url = URL(string: "https://api.github.com/repos/\(repo)/releases?per_page=10") else {
            return nil
        }
        var req = URLRequest(url: url)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        guard let (data, resp) = try? await session.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200...299).contains(http.statusCode),
              let arr = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] else {
            return nil
        }
        for rel in arr {
            let tag = rel["tag_name"] as? String ?? ""
            guard tag.hasPrefix("ios-v") else { continue }
            let assets = rel["assets"] as? [[String: Any]] ?? []
            if let ipa = assets.first(where: { ($0["name"] as? String ?? "").hasSuffix(".ipa") }),
               let dl = ipa["browser_download_url"] as? String, !dl.isEmpty {
                let version = tag.replacingOccurrences(of: "ios-v", with: "").components(separatedBy: "-").first ?? tag
                return AppReleaseInfo(
                    version: version,
                    downloadURL: dl,
                    notes: String((rel["body"] as? String ?? "").prefix(220))
                )
            }
        }
        return nil
    }
}
